"""End-to-end login through the real ASGI app: request code -> (mocked) Brevo
delivery -> verify -> authenticated call -> logout -> access revoked.

Uses the real FastAPI app, the real ``Database`` over mongomock and the real
``AuthService``; only the outbound Brevo HTTP call is replaced."""

from __future__ import annotations

import mongomock
import pytest
from fastapi.testclient import TestClient

import services.auth as auth_mod
import services.db as dbmod
from api.app import app
from config import reset_settings_cache

EMAIL = "buyer@example.com"


class _Resp:
    def __init__(self, code: int) -> None:
        self.status_code, self.text = code, ""


@pytest.fixture
def stack(monkeypatch):
    sent: list[dict] = []

    def fake_post(url, **kw):
        sent.append({"url": url, **kw})
        return _Resp(201)

    monkeypatch.setattr(dbmod, "MongoClient", mongomock.MongoClient)
    monkeypatch.setattr(auth_mod.httpx, "post", fake_post)
    monkeypatch.setenv("NODE_ENV", "test")
    monkeypatch.setenv("MONGODB_URI", "mongodb://test")
    monkeypatch.setenv("BREVO_API_KEY", "xkeysib-test")
    monkeypatch.setenv("OTP_PEPPER", "e2e-pepper")
    monkeypatch.setenv("APP_ACCESS_TOKEN", "")
    reset_settings_cache()
    with TestClient(app) as client:
        yield client, sent
    reset_settings_cache()


def _code(sent: list[dict]) -> str:
    return sent[-1]["json"]["textContent"].split("code is ")[1][:6]


def test_full_login_lifecycle(stack):
    client, sent = stack

    # 1. a protected route is closed to anonymous callers
    assert client.get("/api/system-status").status_code == 401

    # 2. request a code: delivered through Brevo's transactional endpoint
    r = client.post("/api/auth/email/request", json={"email": EMAIL})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert "devCode" not in r.json()                    # never leaked to the browser
    assert sent[-1]["url"] == "https://api.brevo.com/v3/smtp/email"
    assert sent[-1]["headers"]["api-key"] == "xkeysib-test"
    assert sent[-1]["json"]["to"] == [{"email": EMAIL}]

    # 3. a wrong code is refused with a readable error
    bad = client.post("/api/auth/email/verify", json={"email": EMAIL, "code": "000000"})
    assert bad.status_code == 401 and bad.json()["error"] == "wrong code"

    # 4. the emailed code logs in and returns a session
    ok = client.post("/api/auth/email/verify", json={"email": EMAIL, "code": _code(sent)})
    assert ok.status_code == 200 and ok.json()["ok"] is True
    token = ok.json()["token"]
    assert ok.json()["email"] == EMAIL

    # 5. the session opens protected routes, via header or bearer
    assert client.get("/api/system-status", headers={"x-session-token": token}).status_code == 200
    assert client.get("/api/system-status",
                      headers={"authorization": f"Bearer {token}"}).status_code == 200

    # 6. logout revokes it (the auth cache is dropped on logout)
    out = client.post("/api/auth/email/logout", headers={"x-session-token": token})
    assert out.status_code == 200
    assert client.get("/api/system-status", headers={"x-session-token": token}).status_code == 401


def test_provider_outage_is_reported_to_the_browser(stack, monkeypatch):
    client, _ = stack
    monkeypatch.setattr(auth_mod.httpx, "post", lambda *a, **k: _Resp(401))
    r = client.post("/api/auth/email/request", json={"email": EMAIL})
    assert r.status_code == 502 and r.json()["error"] == "email delivery failed"


def test_second_request_inside_cooldown_is_429(stack):
    client, _ = stack
    assert client.post("/api/auth/email/request", json={"email": EMAIL}).status_code == 200
    again = client.post("/api/auth/email/request", json={"email": EMAIL})
    assert again.status_code == 429 and again.json()["error"] == "cooldown"
