import pytest
from pathlib import Path
import asyncio
import re
from types import SimpleNamespace

from starlette.requests import Request
from starlette.responses import Response

from main import _apply_security_headers, security_controls


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_DIRECTIVES = {
    "default-src": "'none'",
    "script-src": "'self'",
    "style-src": "'self' 'unsafe-inline'",
    "connect-src": "'self'",
    "img-src": "'self' data: blob:",
    "font-src": "'self' data:",
    "worker-src": "'self' blob:",
    "manifest-src": "'self'",
    "base-uri": "'none'",
    "form-action": "'self'",
    "object-src": "'none'",
    "frame-ancestors": "'none'",
}


def parse_policy(policy: str) -> dict[str, str]:
    return {
        parts[0]: " ".join(parts[1:])
        for directive in policy.split(";")
        if (parts := directive.strip().split())
    }


def test_security_headers_allow_only_required_same_origin_application_resources():
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})

    async def call_next(_request):
        return Response()

    response = asyncio.run(security_controls(request, call_next))
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    assert response.headers["cross-origin-opener-policy"] == "same-origin"
    assert parse_policy(response.headers["content-security-policy"]) == EXPECTED_DIRECTIVES


def test_sensitive_api_responses_are_never_cached_but_versioned_assets_are(monkeypatch):
    async def call_next(_request):
        return Response()

    monkeypatch.setattr("main.settings.WEB_MODE", True)
    api_request = Request({"type": "http", "method": "GET", "path": "/api/v1/auth/login", "headers": []})
    asset_request = Request({"type": "http", "method": "GET", "path": "/assets/index-abc123.js", "headers": []})

    api_response = asyncio.run(security_controls(api_request, call_next))
    asset_response = asyncio.run(security_controls(asset_request, call_next))

    assert api_response.headers["cache-control"] == "no-store"
    assert api_response.headers["referrer-policy"] == "no-referrer"
    assert asset_response.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_rejected_api_responses_receive_the_same_privacy_headers(monkeypatch):
    monkeypatch.setattr("main.settings.WEB_MODE", True)
    request = Request({"type": "http", "method": "GET", "path": "/api/v1/account/me", "headers": []})
    response = _apply_security_headers(request, Response(status_code=401))

    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["strict-transport-security"] == "max-age=31536000"
    assert response.headers["content-security-policy"]


def test_verified_web_session_identity_is_reused_by_endpoint_dependencies(monkeypatch):
    database = SimpleNamespace()
    session = SimpleNamespace(user_id=17, security_version=4, csrf_hash="unused")
    user = SimpleNamespace(id=17, is_active=True, security_state_version=4)

    class UserQuery:
        def filter(self, *_criteria):
            return self

        def first(self):
            return user

    database.query = lambda _model: UserQuery()

    class DatabaseContext:
        def __enter__(self):
            return database

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr("main.settings.WEB_MODE", True)
    monkeypatch.setattr("main.SessionLocal", DatabaseContext)
    monkeypatch.setattr("main.get_session", lambda db, token: session if db is database and token == "session-token" else None)
    request = Request({
        "type": "http",
        "method": "GET",
        "path": "/api/v1/account/me",
        "headers": [(b"cookie", b"__Host-wealthos-session=session-token")],
    })

    async def call_next(next_request):
        from app.api.v1 import account

        assert next_request.state.authenticated_user_id == 17
        assert next_request.state.authenticated_security_version == 4
        monkeypatch.setattr(account, "get_session", lambda *_args: (_ for _ in ()).throw(AssertionError("session queried twice")))
        assert account.current_user(next_request, database) is user
        return Response()

    response = asyncio.run(security_controls(request, call_next))

    assert response.status_code == 200


def test_legacy_review_queue_bookmark_keeps_query_parameters(monkeypatch):
    from fastapi.testclient import TestClient
    from main import app, settings

    monkeypatch.setattr(settings, "WEB_MODE", True)
    response = TestClient(app).get("/accounting/review-queue?page=2", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/home/accounting/review-queue?page=2"


@pytest.mark.parametrize("entrypoint", ["home", "cpanel"])
def test_frontend_bootstrap_assets_are_same_origin_and_allowed_by_csp(entrypoint):
    html = (ROOT / "frontend" / "dist" / entrypoint / "index.html").read_text(encoding="utf-8")
    script_sources = re.findall(r'<script[^>]+src="([^"]+)"', html)
    stylesheet_tags = re.findall(r'<link[^>]+rel="stylesheet"[^>]*>', html)
    stylesheet_sources = [
        match.group(1)
        for tag in stylesheet_tags
        if (match := re.search(r'href="([^"]+)"', tag))
    ]
    assert script_sources
    assert stylesheet_sources
    assert all(source.startswith("/assets/") for source in script_sources + stylesheet_sources)
    assert EXPECTED_DIRECTIVES["script-src"] == "'self'"
    assert "'self'" in EXPECTED_DIRECTIVES["style-src"]
