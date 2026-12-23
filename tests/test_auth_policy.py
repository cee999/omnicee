"""Dashboard auth policy: what is open, what needs a credential, and that the
middleware actually enforces it. Fails-closed behaviour is the point."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.app import app
from config import Settings, reset_settings_cache
from services.auth import PUBLIC_GET_PATHS, AuthService
from tests.test_auth import _StubDB

APP_TOKEN = "app-token-for-tests"


def _svc(**overrides) -> tuple[AuthService, _StubDB]:
    overrides.setdefault("PUBLIC_DASHBOARD_READ", True)
    cfg = Settings(NODE_ENV="test", APP_ACCESS_TOKEN=APP_TOKEN,
                   **overrides)
    db = _StubDB()
    return AuthService(cfg, db), db  # type: ignore[arg-type]


# ----------------------------------------------------------- policy (pure)
@pytest.mark.parametrize("method,path,expected", [
    ("GET", "/api/market", False),            # public read
    ("HEAD", "/api/signals", False),
    ("GET", "/health", False),                # outside /api
    ("GET", "/", False),                      # static dashboard
    ("OPTIONS", "/api/outcomes", False),      # CORS preflight
    ("POST", "/api/auth/email/request", False),
    ("POST", "/api/auth/email/verify", False),
    ("GET", "/api/ea/signals", False),        # EA secret checked in the route
    ("POST", "/api/outcomes", True),          # mutation of learning data
    ("POST", "/api/alerts/test", True),       # fires real alerts
    ("GET", "/api/outcomes", True),            # not on the public list
    ("GET", "/api/system-status", True),
    ("POST", "/api/market", True),            # public path, but not a GET
    ("GET", "//api/outcomes", True),           # slash tricks must not dodge it
    ("GET", "/api/market/extra", True),       # unknown sub-path fails closed
])
def test_policy_matrix(method, path, expected):
    svc, _ = _svc()
    assert svc.requires_credentials(method, path) is expected


def test_public_reads_close_when_public_dashboard_read_is_off():
    svc, _ = _svc(PUBLIC_DASHBOARD_READ=False)
    for path in sorted(PUBLIC_GET_PATHS):
        if path.startswith("/api/"):
            assert svc.requires_credentials("GET", path) is True, path
    assert svc.requires_credentials("GET", "/health") is False  # liveness stays open


# ------------------------------------------------------------- credentials
def test_app_token_accepted_via_header_and_bearer():
    svc, _ = _svc()
    assert svc.has_valid_credentials({"x-app-token": APP_TOKEN})
    assert svc.has_valid_credentials({"authorization": f"Bearer {APP_TOKEN}"})
    assert not svc.has_valid_credentials({"x-app-token": "wrong"})
    assert not svc.has_valid_credentials({})


def test_no_app_token_configured_means_no_app_token_login():
    cfg = Settings(NODE_ENV="test", APP_ACCESS_TOKEN="")
    svc = AuthService(cfg, _StubDB())  # type: ignore[arg-type]
    assert not svc.has_valid_credentials({"x-app-token": ""})
    assert not svc.has_valid_credentials({"authorization": "Bearer "})


def test_email_session_accepted_and_logout_revokes_immediately():
    svc, db = _svc()
    db.save_session("sess-token", "a@b.co")
    headers = {"authorization": "Bearer sess-token", "x-session-token": "sess-token"}
    assert svc.has_valid_credentials(headers)
    svc.logout("sess-token")                      # must beat the 60 s cache
    assert not svc.has_valid_credentials(headers)


def test_session_lookups_are_cached():
    svc, db = _svc()
    db.save_session("t", "a@b.co")
    calls = []
    real = db.get_session
    db.get_session = lambda tok: (calls.append(tok), real(tok))[1]  # type: ignore[method-assign]
    for _ in range(5):
        assert svc.session_email("t") == "a@b.co"
    assert len(calls) == 1


def test_unknown_session_is_rejected_and_not_cached():
    svc, _ = _svc()
    assert not svc.has_valid_credentials({"x-session-token": "nope"})
    assert "nope" not in svc._session_cache


# ----------------------------------------------- middleware (integration)
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("NODE_ENV", "test")
    monkeypatch.setenv("APP_ACCESS_TOKEN", APP_TOKEN)
    reset_settings_cache()
    with TestClient(app) as c:
        yield c
    reset_settings_cache()


def test_mutations_without_credentials_are_rejected(client):
    for method, path in [("POST", "/api/outcomes"), ("POST", "/api/alerts/test")]:
        r = client.request(method, path, json={})
        assert r.status_code == 401, path
        assert r.json()["error"] == "authentication required"
        assert r.json()["requestId"]
        assert "x-request-id" in r.headers          # 401s still carry a request id


def test_non_public_read_requires_credentials(client):
    assert client.get("/api/outcomes").status_code == 401
    assert client.get("/api/system-status").status_code == 401


def test_only_liveness_is_open_by_default(client):
    assert client.get("/health").status_code == 200          # Render's probe
    assert client.get("/api/health").status_code == 401      # detailed health needs a login


def test_login_flow_is_never_gated(client):
    r = client.post("/api/auth/email/request", json={"email": "not-an-email"})
    assert r.status_code != 401                      # reaches the handler (validates input)


def test_authenticated_request_passes_and_gets_security_headers(client):
    r = client.get("/api/system-status", headers={"x-app-token": APP_TOKEN})
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    csp = r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp
    # TradingView charts need exactly these; scripts must still never be inline or from anywhere else.
    script_src = next(d for d in csp.split(";") if d.strip().startswith("script-src"))
    assert "https://s3.tradingview.com" in script_src
    assert "unsafe-inline" not in script_src and "*" not in script_src
    assert "https://*.tradingview.com" in csp and "https://*.tradingview-widget.com" in csp


def test_default_is_closed_for_institutional_deployments():
    """Nothing is readable without a credential unless explicitly opened."""
    assert Settings(NODE_ENV="test").PUBLIC_DASHBOARD_READ is False
    svc, _ = _svc(PUBLIC_DASHBOARD_READ=False)
    assert svc.requires_credentials("GET", "/api/market")
    assert svc.requires_credentials("GET", "/api/signals")


def test_production_rejects_default_otp_pepper():
    with pytest.raises(ValueError, match="OTP_PEPPER"):
        Settings(NODE_ENV="production", EA_SECRET="x" * 32, MONGODB_URI="mongodb://h/x")


def test_app_shell_is_never_cached_by_the_browser(client):
    r = client.get("/sw.js")
    if r.status_code == 200:
        assert r.headers["cache-control"] == "no-cache"
