from __future__ import annotations

import hashlib
import html
import json
import secrets
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.account import current_user
from app.core.models.user import User
from app.core.settings import settings
from app.database.engine import get_db
from app.security.local_lock import hash_secret
from app.security.models import AdminAuditLog, PasswordResetToken, WebRegistrationSlot, WebSessionRecord
from app.security.web_auth import normalize_username, revoke_user_sessions


router = APIRouter(prefix="/admin", tags=["Administration"])


class AdminUserUpdate(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    full_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=5, max_length=255)
    is_active: bool

    @field_validator("username")
    @classmethod
    def clean_username(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or any(character.isspace() for character in cleaned):
            raise ValueError("auth.username_invalid")
        return cleaned

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned.count("@") != 1 or "." not in cleaned.rsplit("@", 1)[1]:
            raise ValueError("auth.email_invalid")
        return cleaned


class AdminUserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    full_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=5, max_length=255)

    @field_validator("username")
    @classmethod
    def clean_username(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or any(character.isspace() for character in cleaned):
            raise ValueError("auth.username_invalid")
        return cleaned

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned.count("@") != 1 or "." not in cleaned.rsplit("@", 1)[1]:
            raise ValueError("auth.email_invalid")
        return cleaned

def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail={"key": "auth.admin_required"})
    return user


def _user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "email": user.email,
        "is_active": user.is_active,
        "is_admin": user.is_admin,
        "created_at": user.created_at,
        "updated_at": user.updated_at,
    }


def _audit(db: Session, actor_id: int, target_id: int | None, action: str, details: dict | None = None) -> None:
    db.add(AdminAuditLog(actor_user_id=actor_id, target_user_id=target_id, action=action, details=details or {}))


def _send_reset_email(recipient: str, username: str, reset_url: str) -> str:
    if not settings.RESEND_API_KEY or not settings.EMAIL_FROM:
        return "NOT_CONFIGURED"
    payload = json.dumps({
        "from": settings.EMAIL_FROM,
        "to": [recipient],
        "subject": "WealthOS password reset",
        "html": (
            "<div style='font-family:Arial,sans-serif;line-height:1.7;color:#102a43'>"
            "<h2>Reset your WealthOS password</h2>"
            f"<p>Hello {html.escape(username)},</p>"
            "<p>An administrator created a secure password-reset link for your account. "
            f"It expires in {settings.PASSWORD_RESET_MINUTES} minutes and can be used once.</p>"
            f"<p><a href='{html.escape(reset_url, quote=True)}' style='display:inline-block;padding:12px 18px;background:#b8860b;color:white;text-decoration:none;border-radius:8px'>Reset password</a></p>"
            "<p>If you did not expect this message, contact your WealthOS administrator.</p></div>"
        ),
    }).encode("utf-8")
    request = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        method="POST",
        headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            if response.status not in {200, 201, 202}:
                raise RuntimeError(f"Email provider returned {response.status}")
    except (urllib.error.URLError, TimeoutError, RuntimeError) as error:
        raise HTTPException(status_code=502, detail={"key": "admin.email_delivery_failed"}) from error
    return "SENT"


@router.get("/overview")
def overview(db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    now = datetime.now(UTC)
    return {
        "application": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "total_users": db.query(User).count(),
        "active_users": db.query(User).filter(User.is_active.is_(True)).count(),
        "active_sessions": db.query(WebSessionRecord).filter(WebSessionRecord.expires_at > now).count(),
        "pending_password_resets": db.query(PasswordResetToken).filter(
            PasswordResetToken.used_at.is_(None), PasswordResetToken.expires_at > now,
        ).count(),
        "email_configured": bool(settings.RESEND_API_KEY and settings.EMAIL_FROM),
        "email_sender": settings.EMAIL_FROM,
    }


@router.get("/users")
def list_users(db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    return [_user_payload(user) for user in db.query(User).order_by(User.is_admin.desc(), User.id).all()]


@router.post("/users", status_code=201)
def create_user(payload: AdminUserCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    normalized = normalize_username(payload.username)
    if db.query(User).filter(User.username_normalized == normalized).first() is not None:
        raise HTTPException(status_code=409, detail={"key": "auth.username_taken"})
    if db.query(User).filter(User.email == payload.email).first() is not None:
        raise HTTPException(status_code=409, detail={"key": "auth.email_taken"})
    user = User(
        username=payload.username,
        username_normalized=normalized,
        full_name=payload.full_name.strip(),
        email=payload.email,
        password_hash=hash_secret(secrets.token_urlsafe(48)),
        setup_completed=True,
        local_data_acknowledged=True,
        is_active=True,
        is_admin=False,
    )
    db.add(user)
    try:
        db.flush()
        reserved = False
        for slot in range(1, settings.WEB_MAX_USERS + 1):
            try:
                with db.begin_nested():
                    db.add(WebRegistrationSlot(slot=slot, user_id=user.id))
                    db.flush()
                reserved = True
                break
            except IntegrityError:
                continue
        if not reserved:
            raise HTTPException(status_code=409, detail={"key": "auth.registration_full"})
        _audit(db, admin.id, user.id, "USER_CREATED", {"username": user.username, "email": user.email})
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail={"key": "auth.username_taken"}) from error
    db.refresh(user)
    return _user_payload(user)


@router.patch("/users/{user_id}")
def update_user(user_id: int, payload: AdminUserUpdate, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    user = db.query(User).filter(User.id == user_id).with_for_update().first()
    if user is None:
        raise HTTPException(status_code=404, detail={"key": "admin.user_not_found"})
    normalized = normalize_username(payload.username)
    username_owner = db.query(User).filter(User.username_normalized == normalized, User.id != user.id).first()
    if username_owner is not None:
        raise HTTPException(status_code=409, detail={"key": "auth.username_taken"})
    email_owner = db.query(User).filter(User.email == payload.email, User.id != user.id).first()
    if email_owner is not None:
        raise HTTPException(status_code=409, detail={"key": "auth.email_taken"})
    if user.is_admin and not payload.is_active:
        raise HTTPException(status_code=409, detail={"key": "admin.cannot_disable_admin"})
    changes = {
        "username": [user.username, payload.username], "full_name": [user.full_name, payload.full_name],
        "email": [user.email, payload.email], "is_active": [user.is_active, payload.is_active],
    }
    user.username = payload.username
    user.username_normalized = normalized
    user.full_name = payload.full_name.strip()
    user.email = payload.email
    user.is_active = payload.is_active
    if not user.is_active:
        revoke_user_sessions(db, user.id)
    _audit(db, admin.id, user.id, "USER_UPDATED", {key: value for key, value in changes.items() if value[0] != value[1]})
    db.commit()
    db.refresh(user)
    return _user_payload(user)


@router.post("/users/{user_id}/revoke-sessions")
def revoke_sessions(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail={"key": "admin.user_not_found"})
    revoke_user_sessions(db, user.id)
    _audit(db, admin.id, user.id, "SESSIONS_REVOKED")
    db.commit()
    return {"revoked": True}


@router.post("/users/{user_id}/password-reset")
def issue_password_reset(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    user = db.query(User).filter(User.id == user_id, User.is_active.is_(True)).first()
    if user is None:
        raise HTTPException(status_code=404, detail={"key": "admin.user_not_found"})
    now = datetime.now(UTC)
    db.query(PasswordResetToken).filter(
        PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None),
    ).update({PasswordResetToken.used_at: now}, synchronize_session=False)
    raw_token = secrets.token_urlsafe(40)
    reset = PasswordResetToken(
        user_id=user.id,
        requested_by_user_id=admin.id,
        token_hash=hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
        expires_at=now + timedelta(minutes=settings.PASSWORD_RESET_MINUTES),
    )
    db.add(reset)
    reset_url = f"{settings.PUBLIC_BASE_URL.rstrip('/')}/home/reset-password?token={raw_token}"
    deliverable = "@" in user.email and not user.email.endswith(".invalid")
    delivery = _send_reset_email(user.email, user.username or user.full_name, reset_url) if deliverable else "NO_REAL_EMAIL"
    _audit(db, admin.id, user.id, "PASSWORD_RESET_ISSUED", {"delivery": delivery, "expires_minutes": settings.PASSWORD_RESET_MINUTES})
    db.commit()
    response = {"delivery": delivery, "expires_at": reset.expires_at, "email": user.email}
    if delivery != "SENT":
        response["reset_url"] = reset_url
    return response


@router.get("/audit-log")
def audit_log(limit: int = 40, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    rows = db.query(AdminAuditLog).order_by(AdminAuditLog.created_at.desc()).limit(min(max(limit, 1), 100)).all()
    return [{
        "id": row.id, "actor_user_id": row.actor_user_id, "target_user_id": row.target_user_id,
        "action": row.action, "details": row.details, "created_at": row.created_at,
    } for row in rows]
