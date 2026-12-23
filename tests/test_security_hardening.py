"""Security checkpoints: each test pins one protection so it cannot quietly regress."""

from __future__ import annotations

import hashlib

import mongomock
import pytest
from fastapi.testclient import TestClient

import services.auth as auth_mod
import services.db as dbmod
from api.app import app
from config import Settings, reset_settings_cache

EMAIL = "buyer@example.com"


class _Resp:
    status_code, text = 201, ""


@pytest.fixture
def stack(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(dbmod, "MongoClient", mongomock.MongoClient)
    monkeypatch.setattr(auth_mod.httpx, "post", lambda url, **kw: sent.append(kw) or _Resp())
    monkeypatch.setenv("NODE_ENV", "test")
    monkeypatch.setenv("MONGODB_URI", "mongodb://test")
    monkeypatch.setenv("BREVO_API_KEY", "xkeysib-test")
    monkeypatch.setenv("OTP_PEPPER", "hardening-pepper")
    monkeypatch.setenv("APP_ACCESS_TOKEN", "")
    reset_settings_cache()
    yield sent, monkeypatch
    # TestClient's lifespan leaves its services on the shared app; later tests build clients without a
    # lifespan and would inherit this database. Clear what we created.
    for key in ("db", "auth", "limiter", "apikeys", "diagnostics", "startup_report", "calibrator",
                "db_status_cache", "_market_map_cache"):
        app.state._state.pop(key, None)
    reset_settings_cache()


def _code(sent):
    return sent[-1]["json"]["textContent"].split("code is ")[1][:6]


def _login(client, sent, email=EMAIL):
    assert client.post("/api/auth/email/request", json={"email": email}).status_code == 200
    r = client.post("/api/auth/email/verify", json={"email": email, "code": _code(sent)})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_session_tokens_are_stored_only_as_hashes(stack):
    sent, _ = stack
    with TestClient(app) as client:
        token = _login(client, sent)
        rows = list(app.state.db._db().sessions.find({}))
        assert rows and all("token" not in r for r in rows)
        assert rows[0]["tokenHash"] == hashlib.sha256(token.encode()).hexdigest()
        assert token not in repr(rows)
        assert client.get("/api/system-status", headers={"x-session-token": token}).status_code == 200


def test_sessions_issued_before_hashing_still_work_and_can_be_revoked(stack):
    with TestClient(app) as client:
        db = app.state.db._db()
        from datetime import UTC, datetime, timedelta
        db.sessions.insert_one({"token": "legacy-token-123", "email": EMAIL,
                                "expiresAt": datetime.now(UTC) + timedelta(days=1)})
        h = {"x-session-token": "legacy-token-123"}
        assert client.get("/api/system-status", headers=h).status_code == 200
        client.post("/api/auth/email/logout", headers=h)
        assert client.get("/api/system-status", headers=h).status_code == 401


def test_login_code_is_a_keyed_hash_not_a_plain_digest(stack):
    sent, _ = stack
    with TestClient(app) as client:
        client.post("/api/auth/email/request", json={"email": EMAIL})
        row = app.state.db._db().email_otps.find_one({"email": EMAIL})
        code = _code(sent)
        plain = hashlib.sha256(f"{EMAIL}:{code}:hardening-pepper".encode()).hexdigest()
        assert row["codeHash"] != plain and len(row["codeHash"]) == 64
        assert code not in repr(row)


def test_allow_list_blocks_strangers_without_revealing_the_list(stack):
    sent, mp = stack
    mp.setenv("ALLOWED_EMAIL_DOMAINS", "bigbank.com")
    mp.setenv("ALLOWED_EMAILS", "friend@gmail.com")
    reset_settings_cache()
    with TestClient(app) as client:
        stranger = client.post("/api/auth/email/request", json={"email": "eve@evil.com"})
        assert stranger.status_code == 200 and stranger.json()["message"] == "code sent"
        assert sent == []                                              # nothing emailed
        assert app.state.db._db().email_otps.find_one({"email": "eve@evil.com"}) is None
        assert client.post("/api/auth/email/verify", json={"email": "eve@evil.com", "code": "123456"}).status_code == 401
        client.post("/api/auth/email/request", json={"email": "ann@bigbank.com"})
        assert len(sent) == 1                                          # domain member gets a code
        client.post("/api/auth/email/request", json={"email": "friend@gmail.com"})
        assert len(sent) == 2                                          # listed address gets a code


def test_sign_in_is_open_when_no_allow_list_is_set():
    s = Settings(NODE_ENV="test")
    assert s.email_allowed("anyone@anywhere.org")
    s2 = Settings(NODE_ENV="test", ALLOWED_EMAIL_DOMAINS="@Bank.com")
    assert s2.email_allowed("a@bank.com") and not s2.email_allowed("a@bank.com.evil.io")


def test_csp_locks_connections_and_scripts_and_allows_only_secure_pictures(stack):
    with TestClient(app) as client:
        csp = client.get("/health", headers={"host": "omnicee.example.com"}).headers["content-security-policy"]
    parts = {d.strip().split(" ")[0]: d.strip() for d in csp.split(";") if d.strip()}
    assert "https:" not in parts["connect-src"].split() and "wss:" not in parts["connect-src"].split()
    assert "wss://omnicee.example.com" in parts["connect-src"]
    assert "https://nfs.faireconomy.media" in parts["connect-src"]
    # News pictures are hosted on many publisher CDNs: any https image, never plain http or "*".
    assert parts["img-src"] == "img-src 'self' data: https:"
    assert "'unsafe-inline'" not in parts["script-src"] and "'unsafe-eval'" not in csp


def test_hostile_host_header_cannot_inject_into_the_policy(stack):
    with TestClient(app) as client:
        csp = client.get("/health", headers={"host": "x.com; script-src *"}).headers.get("content-security-policy", "")
    assert "script-src *" not in csp


def test_admin_routes_reject_a_plain_login_session(stack):
    sent, _ = stack
    with TestClient(app) as client:
        token = _login(client, sent)
        r = client.get("/api/admin/api-keys", headers={"x-session-token": token})
        assert r.status_code == 403


def test_ea_bridge_is_closed_without_the_shared_secret(stack):
    with TestClient(app) as client:
        assert client.get("/api/ea/signals").status_code in (401, 403, 503)
        assert client.get("/api/ea/signals", headers={"x-ea-secret": "wrong"}).status_code in (401, 403, 503)


def test_protected_routes_fail_closed_with_no_or_bad_credentials(stack):
    with TestClient(app) as client:
        for path in ("/api/signals", "/api/scanner", "/api/edge", "/api/market-map", "/api/news", "/api/outcomes"):
            assert client.get(path).status_code == 401, path
            assert client.get(path, headers={"x-session-token": "x" * 64}).status_code == 401, path
            assert client.get("//" + path.lstrip("/")).status_code in (401, 404), path
