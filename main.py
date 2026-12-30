import sys
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy import text
import hmac
import os

import app.database.model_registry

from app.api.v1.router import api_router
from app.core.settings import settings
from app.security.local_lock import validate_session
from starlette.concurrency import run_in_threadpool

from app.security.web_auth import SESSION_COOKIE, csrf_is_valid, get_session
from app.accounting.services.period_lock import PeriodClosedError
from app.core.models.user import User
from app.database.engine import SessionLocal, engine
from app.core.balance_policy import historical_replay_allows_negative_balances


def _configure_utf8_console() -> None:
    """Keep Arabic request data safe in Windows development logs."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="backslashreplace")


_configure_utf8_console()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from app.investing.services.distribution_sync_scheduler import distribution_sync_loop
    from app.investing.services.month_end_snapshot_scheduler import month_end_snapshot_loop
    from app.core.aramco_statement_reconciliation import (
        reconcile_aramco_employee_statements,
        reconcile_aramco_january_opening,
    )
    from app.core.wadaie_queue_reconciliation import reconcile_statement_verified_wadaie_queue
    from app.core.jazira_statement_reconciliation import reconcile_jazira_statement
    from app.core.d360_statement_reconciliation import reconcile_d360_statement_drafts
    from app.core.approved_bank_queue_reconciliation import reconcile_approved_bank_queue
    from app.core.approved_non_card_transfers import reconcile_approved_non_card_transfers
    from app.core.approved_d360_statement_movements import reconcile_approved_d360_statement_movements
    from app.core.approved_non_card_receipts import reconcile_approved_non_card_receipts
    from app.core.approved_snb_card_purchases import reconcile_approved_snb_card_purchases
    from app.core.approved_capital_and_transfer_queue import reconcile_approved_capital_and_transfers
    from app.core.review_owner_capital_drafts import review_owner_capital_drafts
    from app.core.review_owner_nonfinancial_messages import exclude_owner_nonfinancial_messages
    from app.core.reconcile_stc_reinvestment import reconcile_stc_reinvestment
    from app.core.data_repairs import (
        backfill_snb_capital_november_sale_sms,
        match_snb_capital_november_statement,
        post_confirmed_abyan_us_november_calls,
        post_snb_capital_november_statement,
        prefer_phone_synced_snb_capital_sale_sms,
        restore_statement_matched_snb_capital_transfer,
        reclassify_wadaie_bank_receipts_as_income,
        repair_bsf_reversed_amount_drafts,
        repair_duplicate_snb_capital_transfer,
    )

    if settings.WEB_MODE:
        with SessionLocal() as db:
            repair_duplicate_snb_capital_transfer(db)
            restore_statement_matched_snb_capital_transfer(db)
            reclassify_wadaie_bank_receipts_as_income(db)
            match_snb_capital_november_statement(db)
            backfill_snb_capital_november_sale_sms(db)
            prefer_phone_synced_snb_capital_sale_sms(db)
            post_snb_capital_november_statement(db)
            post_confirmed_abyan_us_november_calls(db)
            reconcile_statement_verified_wadaie_queue(db)
            try:
                result = reconcile_aramco_employee_statements(db)
                if result:
                    logging.getLogger("uvicorn.error").info(
                        "Aramco statement reconciliation committed: %d journals",
                        len(result["journal_ids"]),
                    )
                if reconcile_aramco_january_opening(db) is not None:
                    logging.getLogger("uvicorn.error").info("Aramco January opening reconciliation committed")
            except Exception:
                db.rollback()
                logging.getLogger("uvicorn.error").exception("Aramco statement reconciliation rolled back")
            try:
                jazira_entries = reconcile_jazira_statement(db)
                if jazira_entries:
                    logging.getLogger("uvicorn.error").info(
                        "Aljazira statement reconciliation committed: %d journals", len(jazira_entries),
                    )
            except Exception:
                db.rollback()
                logging.getLogger("uvicorn.error").exception("Aljazira statement reconciliation rolled back")
            try:
                d360_entries = reconcile_d360_statement_drafts(db)
                if d360_entries:
                    logging.getLogger("uvicorn.error").info(
                        "D360 statement reconciliation committed: %d journals", len(d360_entries),
                    )
            except Exception:
                db.rollback()
                logging.getLogger("uvicorn.error").exception("D360 statement reconciliation rolled back")
            try:
                repaired_bsf = repair_bsf_reversed_amount_drafts(db)
                if repaired_bsf:
                    logging.getLogger("uvicorn.error").info(
                        "BSF reversed amount fields repaired: %d", len(repaired_bsf),
                    )
            except Exception:
                db.rollback()
                logging.getLogger("uvicorn.error").exception("BSF draft amount repair rolled back")
        try:
            bank_review = reconcile_approved_bank_queue(engine)
            changes = {operation_id: result for operation_id, result in bank_review.items()
                       if result[0] in {"posted", "ignored"}}
            if changes:
                logging.getLogger("uvicorn.error").info("Approved bank review completed: %s", changes)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Approved bank review interrupted")
        try:
            transfers = reconcile_approved_non_card_transfers(engine)
            changes = {operation_id: result for operation_id, result in transfers.items()
                       if result[0] != "already_reviewed"}
            if changes:
                logging.getLogger("uvicorn.error").info("Approved non-card transfers: %s", changes)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Approved non-card transfer review interrupted")
        try:
            d360_movements = reconcile_approved_d360_statement_movements(engine)
            changes = {operation_id: result for operation_id, result in d360_movements.items()
                       if result[0] != "already_reviewed"}
            if changes:
                logging.getLogger("uvicorn.error").info("Approved D360 October statement movements: %s", changes)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Approved D360 October statement review interrupted")

        try:
            receipts = reconcile_approved_non_card_receipts(engine)
            changes = {operation_id: result for operation_id, result in receipts.items()
                       if result[0] != "already_reviewed"}
            if changes:
                logging.getLogger("uvicorn.error").info("Approved non-card receipts: %s", changes)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Approved non-card receipts interrupted")


        try:
            card_review = reconcile_approved_snb_card_purchases(engine)
            changes = {operation_id: result for operation_id, result in card_review.items()
                       if result[0] != "already_reviewed"}
            if changes:
                logging.getLogger("uvicorn.error").info("Approved SNB 1943 purchases: %s", changes)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Approved SNB 1943 purchases interrupted")

        try:
            from app.core.snb_1943_confirmed_transfers import reconcile_snb_1943_confirmed_transfers
            results = reconcile_snb_1943_confirmed_transfers(engine)
            logging.getLogger("uvicorn.error").info("SNB1943 posting result %s", results)
        except Exception:
            logging.getLogger("uvicorn.error").exception("SNB1943 posting interrupted")

        try:
            from app.core.snb_1943_statement_audit import audit_snb_1943_statement
            with SessionLocal() as db:
                audit = audit_snb_1943_statement(db)
            audit_log = logging.getLogger("uvicorn.error")
            for index, result in audit.get("items", {}).items():
                audit_log.info("SNB1943 audit row %s %s", index, result)
            audit_log.info("SNB1943 audit result %s", {key: value for key, value in audit.items() if key != "items"})
        except Exception:
            logging.getLogger("uvicorn.error").exception("SNB1943 audit failed")

        try:
            capital_review = reconcile_approved_capital_and_transfers(engine)
            changes = {operation_id: result for operation_id, result in capital_review.items()
                       if result[0] != "already_reviewed"}
            if changes:
                logging.getLogger("uvicorn.error").info("Approved capital and transfer review: %s", changes)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Approved capital and transfer review interrupted")
        try:
            with SessionLocal() as db:
                reinvestment = reconcile_stc_reinvestment(db)
            logging.getLogger("uvicorn.error").info("STC reinvestment reconciliation: %s", reinvestment)
        except Exception:
            logging.getLogger("uvicorn.error").exception("STC reinvestment reconciliation rolled back")
        try:
            with SessionLocal() as db:
                capital_drafts = review_owner_capital_drafts(db)
            logging.getLogger("uvicorn.error").info("Owner capital draft review: %s", capital_drafts)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Owner capital draft review interrupted")
        try:
            with SessionLocal() as db:
                excluded = exclude_owner_nonfinancial_messages(db)
            logging.getLogger("uvicorn.error").info("Owner historical review exclusions: %s", excluded)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Owner historical review exclusions interrupted")



    tasks = [
        asyncio.create_task(month_end_snapshot_loop(), name="month-end-portfolio-snapshots"),
        asyncio.create_task(distribution_sync_loop(), name="distribution-sync"),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="WealthOS Personal Finance & Investment Platform",
    lifespan=lifespan,
)

trusted_hosts = [host.strip() for host in settings.TRUSTED_HOSTS.split(",") if host.strip()]
app.add_middleware(TrustedHostMiddleware, allowed_hosts=trusted_hosts)

FRONTEND_DIST = Path(__file__).resolve().parent / "frontend" / "dist"


@app.exception_handler(PeriodClosedError)
async def closed_period_error(_request: Request, exc: PeriodClosedError):
    return JSONResponse(status_code=409, content={"detail": str(exc), "code": "ACCOUNTING_PERIOD_CLOSED"})


def _apply_security_headers(request: Request, response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    if request.url.path.startswith("/assets/"):
        # Vite fingerprints production assets, so they are safe to retain and
        # never become stale. API responses remain private and uncached below.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    else:
        # Revalidate the application shell so each visit sees the latest deploy.
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    if settings.WEB_MODE:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "worker-src 'self' blob:; "
        "manifest-src 'self'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "object-src 'none'; "
        "frame-ancestors 'none'"
    )
    return response


def _load_web_session(token: str):
    with SessionLocal() as db:
        return get_session(db, token)


@app.middleware("http")
async def security_controls(request: Request, call_next):
    request_app = request.scope.get("app")
    app_state = getattr(request_app, "state", None)
    desktop_origin = getattr(app_state, "desktop_origin", None)
    capability = getattr(app_state, "launch_capability", None)
    if desktop_origin and capability:
        expected_host = desktop_origin.removeprefix("http://")
        if request.client is None or request.client.host != "127.0.0.1":
            return _apply_security_headers(request, JSONResponse(status_code=403, content={"detail": "Loopback access only."}))
        if request.headers.get("host") != expected_host or any(
            header in request.headers for header in ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto")
        ):
            return _apply_security_headers(request, JSONResponse(status_code=400, content={"detail": "Invalid local host."}))
        if request.url.path == "/health":
            return _apply_security_headers(request, await call_next(request))
        if request.url.path == getattr(app_state, "bootstrap_path", ""):
            response = RedirectResponse("/", status_code=303)
            response.set_cookie("wealthos_launch", capability, httponly=True, samesite="strict", path="/")
            return _apply_security_headers(request, response)
        supplied = request.cookies.get("wealthos_launch", "")
        if not hmac.compare_digest(supplied, capability):
            return _apply_security_headers(request, JSONResponse(status_code=401, content={"detail": "Missing local launch capability."}))
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if request.headers.get("origin") != desktop_origin or request.headers.get("sec-fetch-site") not in {"same-origin", "none"}:
                return _apply_security_headers(request, JSONResponse(status_code=403, content={"detail": "Invalid local request origin."}))
    public_account_paths = {
        "/api/v1/account/setup-status",
        "/api/v1/account/setup",
        "/api/v1/account/unlock-status",
        "/api/v1/account/unlock",
        "/api/v1/account/recover",
    }
    public_web_paths = {"/api/v1/auth/register", "/api/v1/auth/login", "/api/v1/auth/recover", "/api/v1/auth/password-reset/email", "/api/v1/mobile/pairings/claim"}
    mobile_device_paths = ("/api/v1/mobile/messages/", "/api/v1/mobile/device/")
    if request.url.path.startswith("/api/v1/"):
        if settings.WEB_MODE:
            token = request.cookies.get(SESSION_COOKIE, "")
            session = await run_in_threadpool(_load_web_session, token) if token else None
            is_mobile_device_request = request.url.path.startswith(mobile_device_paths)
            if request.url.path not in public_web_paths and not is_mobile_device_request and session is None:
                return _apply_security_headers(request, JSONResponse(status_code=401, content={"detail": {"key": "auth.required"}}))
            if session is not None:
                # Reuse the identity already verified by the security
                # middleware. Endpoint dependencies still load and verify
                # the active User row, but no longer query the same web
                # session a second time for every API request.
                request.state.authenticated_user_id = session.user_id
                request.state.authenticated_security_version = session.security_version
            if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path not in public_web_paths and not is_mobile_device_request:
                if session is None or not csrf_is_valid(request, session):
                    return _apply_security_headers(request, JSONResponse(status_code=403, content={"detail": {"key": "auth.csrf_invalid"}}))
        else:
            with SessionLocal() as db:
                user = db.query(User).filter(User.id == settings.LOCAL_USER_ID, User.is_active.is_(True)).first()
                if request.url.path not in public_account_paths and (user is None or not user.setup_completed):
                    return _apply_security_headers(request, JSONResponse(status_code=423, content={"detail": "Local setup is required."}))
                if user is not None and user.setup_completed and user.password_hash:
                    store = getattr(app_state, "unlock_sessions", {})
                    app_state.unlock_sessions = store
                    activity_probe = getattr(app_state, "user_activity_probe", None)
                    genuine_activity = bool(activity_probe and activity_probe())
                    unlocked = validate_session(
                        store, request.cookies.get("wealthos_unlock", ""), user_id=user.id,
                        installation_id=str(getattr(app_state, "installation_id", "test-installation")),
                        principal_sid=str(getattr(app_state, "local_principal_sid", "test-principal")),
                        security_version=user.security_state_version, inactivity_minutes=user.lock_timeout_minutes,
                        user_activity=genuine_activity,
                    )
                    request.state.account_unlocked = unlocked
                    if request.url.path not in public_account_paths and not unlocked:
                        return _apply_security_headers(request, JSONResponse(status_code=423, content={"detail": "Local unlock is required."}))
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > 10 * 1024 * 1024:
                return _apply_security_headers(request, JSONResponse(status_code=413, content={"detail": "Request is too large."}))
        except ValueError:
            return _apply_security_headers(request, JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."}))
    response = await call_next(request)
    return _apply_security_headers(request, response)

app.include_router(api_router)


@app.get("/health", tags=["System"])
def health():
    return {"status": "healthy", "application": settings.APP_NAME, "version": settings.APP_VERSION}


@app.get("/ready", tags=["System"])
def ready():
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
            if settings.WEB_MODE:
                expected_head = os.getenv("MIGRATION_HEAD")
                actual_heads = db.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
                if not expected_head or actual_heads != [expected_head]:
                    return JSONResponse(status_code=503, content={"status": "not_ready"})
    except Exception:
        return JSONResponse(status_code=503, content={"status": "not_ready"})
    return {
        "status": "ready",
        "historical_replay_negative_balances": historical_replay_allows_negative_balances(),
    }


@app.get("/")
def root():
    if settings.WEB_MODE:
        return RedirectResponse("/home", status_code=307)
    return {
        "application": settings.APP_NAME,
        "status": "running",
        "version": settings.APP_VERSION,
    }


@app.get("/home", include_in_schema=False)
def wealthos_home():
    home_file = FRONTEND_DIST / "home" / "index.html"
    if settings.WEB_MODE and home_file.is_file():
        return FileResponse(home_file)
    return JSONResponse(status_code=503, content={"detail": "WealthOS frontend is unavailable."})


@app.get("/cpanel", include_in_schema=False)
def control_panel():
    panel_file = FRONTEND_DIST / "cpanel" / "index.html"
    if settings.WEB_MODE and panel_file.is_file():
        return FileResponse(panel_file)
    return JSONResponse(status_code=503, content={"detail": "Control panel is unavailable."})


@app.get("/admin", include_in_schema=False)
def legacy_control_panel_redirect():
    return RedirectResponse("/cpanel", status_code=307)


@app.get("/reset-password", include_in_schema=False)
def legacy_password_reset_redirect(request: Request):
    suffix = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/home/reset-password{suffix}", status_code=307)


# Preserve bookmarks created before the main application moved under /home.
LEGACY_APP_SECTIONS = {
    "accounting", "activity", "analytics", "bank-accounts", "credit-cards",
    "e-wallets", "focus", "index", "investing", "library", "operations",
    "portfolios", "properties", "reporting", "savings", "search", "settings",
}


@app.get("/{requested_path:path}", include_in_schema=False)
def web_frontend(request: Request, requested_path: str):
    if not settings.WEB_MODE:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    if requested_path == "api" or requested_path.startswith("api/"):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    requested_file = (FRONTEND_DIST / requested_path).resolve()
    try:
        requested_file.relative_to(FRONTEND_DIST.resolve())
    except ValueError:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    if requested_file.is_file():
        return FileResponse(requested_file)
    if requested_path == "home" or requested_path.startswith("home/"):
        index_file = FRONTEND_DIST / "home" / "index.html"
    elif requested_path == "cpanel" or requested_path.startswith("cpanel/"):
        index_file = FRONTEND_DIST / "cpanel" / "index.html"
    elif requested_path.split("/", 1)[0] in LEGACY_APP_SECTIONS:
        target = request.url.replace(path=f"/home/{requested_path}")
        return RedirectResponse(target.path + (f"?{target.query}" if target.query else ""), status_code=307)
    else:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    if index_file.is_file():
        return FileResponse(index_file)
    return JSONResponse(status_code=503, content={"detail": "Web frontend is unavailable."})
