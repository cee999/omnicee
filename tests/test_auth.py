"""AuthService OTP tests — failed delivery must never be reported as success."""

from __future__ import annotations

from datetime import datetime, timedelta

import services.auth as services_mod
from config import Settings
from services.auth import AuthService


class _StubDB:
    """In-memory stand-in for the Mongo-backed store."""

    def __init__(self) -> None:
        self.otps: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.email_users: list[str] = []

    save_ok = True  # flip to False to simulate Mongo being down

    def save_otp(self, email: str, code_hash: str, ttl_minutes: int = 10) -> bool:
        if not self.save_ok:
            return False
        self.otps[email] = {
            "codeHash": code_hash,
            "attempts": 0,
            "expiresAt": datetime.now() + timedelta(minutes=ttl_minutes),
        }
        return True

    def get_otp(self, email: str) -> dict | None:
        return self.otps.get(email)

    def increment_otp_attempts(self, email: str) -> None:
        row = self.otps.get(email)
        if row is not None:
            row["attempts"] = row.get("attempts", 0) + 1

    def delete_otp(self, email: str) -> None:
        self.otps.pop(email, None)

    def save_session(self, token: str, email: str, ttl_days: int = 30) -> None:
        self.sessions[token] = {"token": token, "email": email, "expiresAt": datetime.now() + timedelta(days=ttl_days)}

    def get_session(self, token: str) -> dict | None:
        row = self.sessions.get(token)
        if row and row["expiresAt"] > datetime.now():
            return row
        return None

    def delete_session(self, token: str) -> None:
        self.sessions.pop(token, None)

    def upsert_email_user(self, email: str) -> None:
        if email not in self.email_users:
            self.email_users.append(email)


class _FakeResponse:
    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


def _service(monkeypatch, status_codes, brevo_key="xkeysib-x", allow_dev=False):
    codes = iter(status_codes) if isinstance(status_codes, list) else iter([status_codes] * 10)
    calls: list[list] = []

    def _fake_post(url, **kwargs):
        calls.append([kwargs])
        return _FakeResponse(next(codes))

    if brevo_key:
        monkeypatch.setattr(services_mod.httpx, "post", _fake_post)
    cfg = Settings(
        NODE_ENV="test",
        BREVO_API_KEY=brevo_key,
        ALLOW_DEV_OTP=allow_dev,
        OTP_PEPPER="test-pepper",
    )
    return AuthService(cfg, _StubDB()), calls


def test_provider_failure_is_surfaced_not_hidden(monkeypatch):
    """Brevo rejects the request: the client must hear about it (HTTP 502), not 'code sent'."""
    service, _ = _service(monkeypatch, 400)
    out = service.request_otp("desk@example.com", "1.2.3.4")
    assert out == {"ok": False, "error": "email delivery failed", "status": 502}


def test_provider_success_is_reported(monkeypatch):
    service, _ = _service(monkeypatch, 201)
    out = service.request_otp("desk@example.com", "1.2.3.4")
    assert out["ok"] is True
    assert "devCode" not in out
    assert out["expiresInSec"] == 600


def test_dev_fallback_when_allowed(monkeypatch):
    """Rejection + ALLOW_DEV_OTP: fallback preserved, code surfaced on screen."""
    service, _ = _service(monkeypatch, 400, allow_dev=True)
    out = service.request_otp("desk@example.com", "1.2.3.4")
    assert out["ok"] is True
    assert len(out.get("devCode", "")) == 6


def test_dev_fallback_when_not_configured(monkeypatch):
    """No Brevo key: fallback works without calling the provider."""
    service, calls = _service(monkeypatch, None, brevo_key="")
    out = service.request_otp("desk@example.com", "1.2.3.4")
    assert out["ok"] is True
    assert len(out.get("devCode", "")) == 6
    assert calls == []


def test_cooldown_cooldown_blocks_immediate_retry(monkeypatch):
    service, _ = _service(monkeypatch, [201, 201])
    assert service.request_otp("desk@example.com", "1.2.3.4")["ok"] is True
    retry = service.request_otp("desk@example.com", "1.2.3.4")
    assert retry == {"ok": False, "error": "cooldown", "status": 429}


def test_wrong_code_never_verifies(monkeypatch):
    """Guard on the verify side: hash mismatch increments attempts and rejects."""
    service, _ = _service(monkeypatch, 201)
    assert service.request_otp("desk@example.com", "1.2.3.4")["ok"] is True
    out = service.verify_otp("desk@example.com", "000000")
    assert out == {"ok": False, "error": "wrong code", "status": 401}


# ------------------------------------------------------- hardening additions
def test_code_is_not_emailed_when_it_could_not_be_stored(monkeypatch):
    """Mongo down: emailing a code that can never verify is a silent failure."""
    service, calls = _service(monkeypatch, 201)
    service.db.save_ok = False
    out = service.request_otp("desk@example.com", "1.2.3.4")
    assert out["ok"] is False and out["status"] == 503
    assert calls == []                      # no email went out
    service.db.save_ok = True               # outage over: user may retry at once
    assert service.request_otp("desk@example.com", "1.2.3.4")["ok"] is True


def test_email_carries_html_and_text_and_the_code(monkeypatch):
    service, calls = _service(monkeypatch, 201)
    out = service.request_otp("desk@example.com", "1.2.3.4")
    assert out["ok"] is True
    payload = calls[0][0]["json"]
    code = payload["textContent"].split("code is ")[1][:6]
    assert code.isdigit() and len(code) == 6
    assert code in payload["htmlContent"] and code in payload["subject"]
    assert payload["to"] == [{"email": "desk@example.com"}]
    # the code that was mailed is the code that verifies
    assert service.verify_otp("desk@example.com", code)["ok"] is True


def test_otp_is_single_use_and_locks_after_five_wrong_guesses(monkeypatch):
    service, calls = _service(monkeypatch, 201)
    service.request_otp("desk@example.com", "1.2.3.4")
    code = calls[0][0]["json"]["textContent"].split("code is ")[1][:6]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert service.verify_otp("desk@example.com", wrong)["error"] == "wrong code"
    # locked: even the right code is refused now
    assert service.verify_otp("desk@example.com", code)["error"] == "too many attempts"


def test_used_code_cannot_be_replayed(monkeypatch):
    service, calls = _service(monkeypatch, 201)
    service.request_otp("desk@example.com", "1.2.3.4")
    code = calls[0][0]["json"]["textContent"].split("code is ")[1][:6]
    assert service.verify_otp("desk@example.com", code)["ok"] is True
    assert service.verify_otp("desk@example.com", code)["ok"] is False


def test_expired_code_is_rejected(monkeypatch):
    service, calls = _service(monkeypatch, 201)
    service.request_otp("desk@example.com", "1.2.3.4")
    code = calls[0][0]["json"]["textContent"].split("code is ")[1][:6]
    service.db.otps["desk@example.com"]["expiresAt"] = datetime.now() - timedelta(seconds=1)
    assert service.verify_otp("desk@example.com", code)["error"] == "code expired"


def test_rate_limit_memory_is_bounded(monkeypatch):
    """Abuse with many distinct emails must not grow memory forever."""
    import time as _t
    service, _ = _service(monkeypatch, 201)
    for i in range(50):
        service.request_otp(f"u{i}@example.com", f"10.0.0.{i}")
    assert len(service._last_otp_sent) == 50
    later = _t.time() + 90000               # past every window
    service._last_sweep = 0.0
    service._sweep_rate_logs(later)
    assert not service._last_otp_sent
    assert not service._otp_email_log and not service._otp_ip_log
