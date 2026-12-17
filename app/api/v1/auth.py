import hashlib
import html
import secrets
from datetime import UTC, datetime
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.models.user import User
from app.core.settings import settings
from app.database.engine import get_db
from app.security.local_lock import (
    generate_recovery_code,
    hash_secret,
    needs_rehash,
    normalize_recovery_code,
    validate_new_password,
    verify_secret,
)
from app.security.models import WebInviteCode, WebRegistrationSlot
from app.security.web_auth import CSRF_COOKIE, SESSION_COOKIE, check_rate_limit, client_key, get_session, issue_session, normalize_username, revoke_session, revoke_user_sessions

router = APIRouter(prefix="/auth", tags=["Authentication"])


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=256)
    locale: str = Field(default="en", pattern="^(ar|en)$")
    invite_code: str = Field(min_length=16, max_length=128)

    @field_validator("username")
    @classmethod
    def clean_username(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or any(character.isspace() for character in cleaned):
            raise ValueError("auth.username_invalid")
        return cleaned


class LoginCredentials(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=256)


class RecoveryCredentials(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    recovery_code: str = Field(min_length=32, max_length=80)
    new_password: str = Field(min_length=12, max_length=256)


class TestUserResetRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=256)


DUMMY_PASSWORD_HASH = hash_secret("wealthos-constant-time-dummy-password")


def _require_admin(request: Request, db: Session) -> User:
    session = get_session(db, request.cookies.get(SESSION_COOKIE, ""))
    if session is None:
        raise HTTPException(status_code=401, detail={"key": "auth.required"})
    user = db.query(User).filter(User.id == session.user_id, User.is_active.is_(True)).first()
    if user is None or not user.is_admin or user.security_state_version != session.security_version:
        raise HTTPException(status_code=403, detail={"key": "auth.admin_required"})
    return user


@router.get("/admin/testing-users", response_class=HTMLResponse)
def testing_users_page(request: Request, db: Session = Depends(get_db)):
    _require_web()
    _require_admin(request, db)
    users = db.query(User).filter(User.is_admin.is_(False)).order_by(User.id).all()
    rows = "".join(
        f'<option value="{user.id}">{html.escape(user.username or f"User {user.id}")}</option>'
        for user in users
    )
    if not rows:
        rows = '<option value="">No testing users found</option>'
    return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8"><title>WealthOS | Testing users</title>
<style>body{{font-family:system-ui;max-width:620px;margin:50px auto;padding:24px;color:#102a43}}label{{display:block;margin:16px 0 6px}}input,select,button{{width:100%;box-sizing:border-box;padding:12px;border:1px solid #c9d4df;border-radius:9px}}button{{margin-top:20px;background:#b8860b;color:white;font-weight:700;cursor:pointer}}pre{{white-space:pre-wrap;background:#f4f7fa;padding:14px;border-radius:9px}}</style></head><body>
<h1>Reset testing user</h1><p>This permanently wipes only the selected non-admin account and creates a clean replacement.</p>
<form id="reset-form" method="post" action="/api/v1/auth/admin/testing-users/reset">
<label>Existing testing account</label><select id="uid" name="user_id">{rows}</select>
<label>New username</label><input id="username" name="username" value="tester_friend" autocomplete="off">
<label>New temporary password</label><input id="password" name="password" type="password" autocomplete="new-password">
<button type="submit">Wipe and reset account</button></form><pre id="result"></pre>
<script src="/api/v1/auth/admin/testing-users.js"></script>
</body></html>""")


@router.get("/admin/testing-users.js")
def testing_users_script(request: Request, db: Session = Depends(get_db)):
    _require_web()
    _require_admin(request, db)
    return Response(content="""
const form=document.getElementById('reset-form');
form.addEventListener('submit',async(event)=>{
 event.preventDefault();
 const csrf=decodeURIComponent((document.cookie.split('; ').find(v=>v.startsWith('__Host-wealthos-csrf='))||'=').split('=')[1]||'');
 const response=await fetch(`/api/v1/auth/admin/testing-users/${document.getElementById('uid').value}/reset`,{
  method:'POST',credentials:'same-origin',headers:{'content-type':'application/json','x-csrf-token':csrf},
  body:JSON.stringify({username:document.getElementById('username').value,password:document.getElementById('password').value})
 });
 document.getElementById('result').textContent=JSON.stringify(await response.json(),null,2);
});
""", media_type="application/javascript")


@router.post("/admin/testing-users/reset")
async def reset_testing_user_form(request: Request, db: Session = Depends(get_db)):
    origin = request.headers.get("origin", "").rstrip("/")
    expected_origin = str(request.base_url).rstrip("/")
    if origin != expected_origin:
        raise HTTPException(status_code=403, detail={"key": "auth.csrf_invalid"})
    values = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
    try:
        user_id = int(values.get("user_id", [""])[0])
        payload = TestUserResetRequest(
            username=values.get("username", [""])[0],
            password=values.get("password", [""])[0],
        )
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=400, detail={"key": "auth.invalid_request"}) from error
    return reset_testing_user(user_id, payload, request, db)


@router.post("/admin/testing-users/{user_id}/reset")
def reset_testing_user(user_id: int, payload: TestUserResetRequest, request: Request, db: Session = Depends(get_db)):
    _require_web()
    _require_admin(request, db)
    try:
        validate_new_password(payload.password)
    except ValueError as error:
        raise HTTPException(status_code=400, detail={"key": "auth.password_weak"}) from error
    normalized = normalize_username(payload.username)
    target = db.query(User).filter(User.id == user_id, User.is_admin.is_(False)).with_for_update().first()
    if target is None:
        raise HTTPException(status_code=404, detail={"key": "auth.user_not_found"})
    conflict = db.query(User).filter(User.username_normalized == normalized, User.id != target.id).first()
    if conflict is not None:
        raise HTTPException(status_code=409, detail={"key": "auth.username_taken"})
    invite = db.query(WebInviteCode).filter(WebInviteCode.used_by_user_id == target.id).with_for_update().first()
    if invite is None or invite.is_admin:
        raise HTTPException(status_code=409, detail={"key": "auth.invite_invalid"})
    invite.used_by_user_id = None
    invite.used_at = None
    db.flush()
    db.query(User).filter(User.id == target.id).delete(synchronize_session=False)
    db.flush()
    recovery_code = generate_recovery_code()
    replacement = User(
        email=f"{secrets.token_hex(12)}@account.wealthos.invalid",
        username=payload.username.strip(), username_normalized=normalized,
        full_name=payload.username.strip(), password_hash=hash_secret(payload.password),
        recovery_code_hash=hash_secret(normalize_recovery_code(recovery_code)),
        preferred_language="ar", locale="ar", setup_completed=True,
        local_data_acknowledged=True, is_active=True, is_admin=False,
    )
    db.add(replacement)
    db.flush()
    invite.used_by_user_id = replacement.id
    invite.used_at = datetime.now(UTC)
    for slot in range(1, settings.WEB_MAX_USERS + 1):
        try:
            with db.begin_nested():
                db.add(WebRegistrationSlot(slot=slot, user_id=replacement.id))
                db.flush()
            break
        except IntegrityError:
            continue
    else:
        db.rollback()
        raise HTTPException(status_code=409, detail={"key": "auth.registration_full"})
    db.commit()
    return {"username": replacement.username, "recovery_code": recovery_code, "wiped": True}


def _require_web() -> None:
    if not settings.WEB_MODE:
        raise HTTPException(status_code=404, detail={"key": "auth.web_only"})


def _set_auth_cookies(response: Response, token: str, csrf: str) -> None:
    common = {"secure": settings.COOKIE_SECURE, "samesite": "strict", "path": "/", "max_age": settings.WEB_SESSION_HOURS * 3600}
    response.set_cookie(SESSION_COOKIE, token, httponly=True, **common)
    response.set_cookie(CSRF_COOKIE, csrf, httponly=False, **common)


@router.post("/register", status_code=201)
def register(payload: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    _require_web()
    check_rate_limit(db, client_key(request, "register"), 20, 3600)
    try:
        validate_new_password(payload.password)
    except ValueError as error:
        raise HTTPException(status_code=400, detail={"key": "auth.password_weak"}) from error
    normalized = normalize_username(payload.username)
    if len(normalized) < 3:
        raise HTTPException(status_code=400, detail={"key": "auth.username_invalid"})
    try:
        invite_hash = hashlib.sha256(payload.invite_code.strip().encode("utf-8")).hexdigest()
        invite = db.query(WebInviteCode).filter(WebInviteCode.code_hash == invite_hash, WebInviteCode.used_by_user_id.is_(None)).with_for_update().first()
        if invite is None:
            db.rollback()
            raise HTTPException(status_code=403, detail={"key": "auth.invite_invalid"})
        if invite.is_admin and db.query(User).filter(User.is_admin.is_(True)).first() is not None:
            db.rollback()
            raise HTTPException(status_code=403, detail={"key": "auth.invite_invalid"})
        user = None
        if invite.is_admin:
            # A restored local database owns its financial rows through the
            # legacy placeholder user. Claim that row for the first admin so
            # the imported data remains visible in the web account.
            user = db.query(User).filter(
                User.id == settings.LOCAL_USER_ID,
                User.username.is_(None),
            ).with_for_update().first()
        if user is None:
            user = User(
                email=f"{secrets.token_hex(12)}@account.wealthos.invalid",
                full_name=payload.username,
                password_hash=hash_secret(payload.password),
                preferred_language=payload.locale,
                locale=payload.locale,
            )
            db.add(user)
        user.username = payload.username
        user.username_normalized = normalized
        if user.id != settings.LOCAL_USER_ID or not user.full_name:
            user.full_name = payload.username
        recovery_code = generate_recovery_code()
        user.password_hash = hash_secret(payload.password)
        user.recovery_code_hash = hash_secret(normalize_recovery_code(recovery_code))
        user.setup_completed = True
        user.local_data_acknowledged = True
        user.is_active = True
        user.is_admin = invite.is_admin
        db.flush()
        invite.used_by_user_id = user.id
        invite.used_at = datetime.now(UTC)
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
            db.rollback()
            raise HTTPException(status_code=403, detail={"key": "auth.registration_full"})
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail={"key": "auth.username_taken"}) from error
    db.refresh(user)
    token, csrf = issue_session(db, user.id, user.security_state_version)
    _set_auth_cookies(response, token, csrf)
    return {"id": user.id, "username": user.username, "locale": user.locale, "is_admin": user.is_admin,
            "recovery_code": recovery_code}


@router.post("/login")
def login(payload: LoginCredentials, request: Request, response: Response, db: Session = Depends(get_db)):
    _require_web()
    normalized = normalize_username(payload.username)
    check_rate_limit(db, client_key(request, f"login:{normalized}"), 10, 300)
    user = db.query(User).filter(User.username_normalized == normalized, User.is_active.is_(True)).first()
    valid = verify_secret(payload.password, user.password_hash if user is not None else DUMMY_PASSWORD_HASH)
    if user is None or not valid:
        raise HTTPException(status_code=401, detail={"key": "auth.invalid_credentials"})
    if needs_rehash(user.password_hash):
        user.password_hash = hash_secret(payload.password)
    db.commit()
    token, csrf = issue_session(db, user.id, user.security_state_version)
    _set_auth_cookies(response, token, csrf)
    return {"id": user.id, "username": user.username, "locale": user.locale, "is_admin": user.is_admin}


@router.post("/recover")
def recover(payload: RecoveryCredentials, request: Request, response: Response, db: Session = Depends(get_db)):
    _require_web()
    normalized = normalize_username(payload.username)
    check_rate_limit(db, client_key(request, f"recover:{normalized}"), 8, 900)
    user = db.query(User).filter(User.username_normalized == normalized, User.is_active.is_(True)).first()
    supplied_code = normalize_recovery_code(payload.recovery_code)
    valid = verify_secret(
        supplied_code,
        user.recovery_code_hash if user is not None and user.recovery_code_hash else DUMMY_PASSWORD_HASH,
    )
    if user is None or not valid:
        raise HTTPException(status_code=401, detail={"key": "auth.recovery_invalid"})
    try:
        validate_new_password(payload.new_password)
    except ValueError as error:
        raise HTTPException(status_code=400, detail={"key": "auth.password_weak"}) from error
    replacement_code = generate_recovery_code()
    user.password_hash = hash_secret(payload.new_password)
    user.recovery_code_hash = hash_secret(normalize_recovery_code(replacement_code))
    user.security_state_version += 1
    db.commit()
    revoke_user_sessions(db, user.id)
    token, csrf = issue_session(db, user.id, user.security_state_version)
    _set_auth_cookies(response, token, csrf)
    return {"recovered": True, "recovery_code": replacement_code}


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    _require_web()
    revoke_session(db, request.cookies.get(SESSION_COOKIE, ""))
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return {"logged_out": True}


@router.post("/logout-all")
def logout_all(request: Request, response: Response, db: Session = Depends(get_db)):
    _require_web()
    session = get_session(db, request.cookies.get(SESSION_COOKIE, ""))
    if session is None:
        raise HTTPException(status_code=401, detail={"key": "auth.required"})
    revoke_user_sessions(db, session.user_id)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return {"logged_out_all": True}
