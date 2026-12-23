"""Authentication.

Three mechanisms:
  1. APP_ACCESS_TOKEN — static bearer (`x-app-token`), timing-safe.
  2. Email OTP sessions — Brevo delivery, peppered SHA-256 code hashes,
     Mongo-backed sessions (30 days). The single web login path; no
     second factor layered on top.

The dashboard-read policy is ported verbatim from `dashboardReadAuth`:
public GET list first, then app token, then email session.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time
from collections.abc import Mapping
from typing import Any

import httpx

from config import Settings
from services.ratelimit import fingerprint

from .db import Database

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

PUBLIC_GET_PATHS = {
    "/api/market", "/api/candles", "/api/health", "/health", "/api/calendar",
    "/api/news", "/api/signals", "/api/audit-trail", "/api/outlook",
    "/api/heatmap", "/api/stats", "/api/levels", "/api/watchlist",
    "/api/desk-brief", "/api/sentiment", "/api/hurst", "/api/analysis",
    "/api/telemetry", "/api/equity-curve", "/api/cache/status", "/api/learning",
}


# Routes under /api that carry their own credentials, or ARE the login flow,
# and therefore must not be gated by the dashboard policy:
#   /api/auth/*  — request/verify/logout/me for the email-OTP login itself
#   /api/ea/*    — MT5 Expert Advisor bridge, every route checks EA_SECRET
#   /api/v1/*    — institutional API; the router's require_api_key dependency
#                  authenticates every route (tests/test_api_v1.py enforces that)
AUTH_EXEMPT_PREFIXES = ("/api/auth/", "/api/ea/", "/api/v1/")
AUTH_EXEMPT_PATHS = frozenset({
    "/api/socket-health",
})
# A verified session is remembered this long so a dashboard polling ~20
# endpoints does not turn into ~20 Mongo reads per refresh. This is also the
# worst-case delay before a logout/revocation takes effect.
SESSION_CACHE_TTL_S = 60.0
SESSION_CACHE_MAX = 1000
# If Mongo is down, a session that validated recently is still honoured this
# long, so a database blip cannot log everybody out.
SESSION_STALE_GRACE_S = 600.0
OTP_COOLDOWN_S = 30.0          # minimum gap between codes for one email
RATE_SWEEP_INTERVAL_S = 300.0  # how often expired rate-limit rows are dropped


class AuthBackendUnavailable(Exception):
    """The session store could not be reached. Distinct from "invalid
    session": callers answer 503 so the client keeps its login and retries."""


def timing_safe_eq(a: str, b: str) -> bool:
    return hmac.compare_digest((a or "").encode(), (b or "").encode())


def _otp_email_html(code: str) -> str:
    """Minimal, table-free transactional email. ``code`` is six digits we
    generated ourselves, so nothing user-supplied is interpolated."""
    return (
        '<div style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;'
        'max-width:420px;margin:0 auto;padding:24px;color:#111">'
        '<h2 style="margin:0 0 12px;font-size:18px">OMNICEE sign-in</h2>'
        '<p style="margin:0 0 16px;font-size:14px;color:#444">Use this code to finish signing in:</p>'
        f'<p style="margin:0 0 16px;font-size:32px;font-weight:700;letter-spacing:8px">{code}</p>'
        '<p style="margin:0;font-size:12px;color:#666">It expires in 10 minutes. If you did not '
        'request it, you can ignore this email: nobody can sign in without the code.</p>'
        '</div>'
    )


class AuthService:
    def __init__(self, settings: Settings, db: Database) -> None:
        self.cfg = settings
        self.db = db
        # OTP rate limiting: email -> [timestamps], ip -> [timestamps]
        self._otp_email_log: dict[str, list[float]] = {}
        self._otp_ip_log: dict[str, list[float]] = {}
        self._last_otp_sent: dict[str, float] = {}
        self._last_sweep = 0.0
        # token -> (fresh_until_monotonic, email, stale_until_monotonic)
        self._session_cache: dict[str, tuple[float, str, float]] = {}

    # ------------------------------------------------------------ app token
    def check_app_token(self, token: str | None) -> bool:
        expected = self.cfg.APP_ACCESS_TOKEN
        if not expected:
            return False
        return bool(token) and timing_safe_eq(token.strip(), expected.strip())

    # ------------------------------------------------------------ email otp
    def _code_hash(self, email: str, code: str) -> str:
        """Keyed hash (HMAC-SHA256) of the login code. The pepper never leaves the server, so a
        leaked database row cannot be brute-forced offline without it."""
        return hmac.new(self.cfg.OTP_PEPPER.encode(), f"{email}:{code}".encode(), hashlib.sha256).hexdigest()

    def _sweep_rate_logs(self, now: float) -> None:
        """Drop expired rate-limit rows so the maps stay bounded under abuse
        (every distinct email/IP would otherwise live in memory forever)."""
        if now - self._last_sweep < RATE_SWEEP_INTERVAL_S:
            return
        self._last_sweep = now
        for store, window in ((self._otp_email_log, 86400.0), (self._otp_ip_log, 3600.0)):
            for key in [k for k, rows in store.items() if not rows or now - rows[-1] >= window]:
                del store[key]
        for key in [k for k, t in self._last_otp_sent.items() if now - t >= OTP_COOLDOWN_S]:
            del self._last_otp_sent[key]

    def request_otp(self, email: str, ip: str) -> dict[str, Any]:
        """Send a 6-digit OTP. Returns {ok, message?, error?, devCode?}."""
        email = (email or "").strip().lower()
        if not EMAIL_RE.match(email):
            return {"ok": False, "error": "invalid email"}
        if not self.cfg.email_allowed(email):
            # Answer exactly as for an allowed address, send nothing, store nothing: the response
            # must not reveal who is on the list.
            log.info("sign-in code requested for an address outside the allow-list")
            return {"ok": True, "message": "code sent", "expiresInSec": 600}
        now = time.time()
        self._sweep_rate_logs(now)
        if now - self._last_otp_sent.get(email, 0) < OTP_COOLDOWN_S:
            return {"ok": False, "error": "cooldown", "status": 429}
        self._last_otp_sent[email] = now

        def _prune(key: str, store: dict[str, list[float]], window: float, cap: int) -> bool:
            rows = [t for t in store.get(key, []) if now - t < window]
            if len(rows) >= cap:
                store[key] = rows
                return False
            rows.append(now)
            store[key] = rows
            return True

        if not _prune(email, self._otp_email_log, 86400, 8):
            return {"ok": False, "error": "daily limit reached", "status": 429}
        if not _prune(ip, self._otp_ip_log, 3600, 20):
            return {"ok": False, "error": "hourly limit reached", "status": 429}

        code = str(secrets.randbelow(900000) + 100000)
        if not self.db.save_otp(email, self._code_hash(email, code)):
            # Nothing was stored, so any code we emailed could never verify.
            # Fail visibly (rule 4/9) and give the user their retry back.
            self._last_otp_sent.pop(email, None)
            return {"ok": False, "error": "sign-in is temporarily unavailable, try again shortly",
                    "status": 503}
        sent_via = self._send_email(email, code)
        if sent_via == "none":
            # Brevo configured but the provider rejected the send. Reporting
            # success here makes the user wait for an email that never comes
            # (project rule 4/5/9: silence is not success — surface the
            # failure visibly). The route turns this into HTTP 502.
            return {"ok": False, "error": "email delivery failed", "status": 502}
        out: dict[str, Any] = {"ok": True, "message": "code sent", "expiresInSec": 600}
        if sent_via == "dev":
            out["devCode"] = code
        return out

    def _send_email(self, email: str, code: str) -> str:
        subject = f"{code} is your OMNICEE sign-in code"
        text = (f"Your OMNICEE sign-in code is {code}.\n\n"
                "It expires in 10 minutes. If you did not request it, ignore this email: "
                "nobody can sign in without the code.")
        html = _otp_email_html(code)
        if self.cfg.BREVO_API_KEY:
            try:
                sender = self.cfg.EMAIL_FROM
                m = re.match(r'^(?:"?([^"<]*)"?\s*)<(.+)>$', sender)
                sender_email = m.group(2) if m else sender
                sender_name = (m.group(1) if m else "OMNICEE") or "OMNICEE"
                r = httpx.post(
                    "https://api.brevo.com/v3/smtp/email",
                    headers={"api-key": self.cfg.BREVO_API_KEY, "content-type": "application/json"},
                    json={"sender": {"name": sender_name, "email": sender_email},
                          "to": [{"email": email}], "subject": subject,
                          "htmlContent": html, "textContent": text},
                    timeout=10,
                )
                if r.status_code in (200, 201):
                    return "brevo"
                log.error("brevo send failed status=%s body=%s", r.status_code, r.text[:200])
            except Exception:
                log.exception("brevo send failed")
        # Dev fallback: no email provider configured. The code is returned to
        # the caller only in non-production (checked by the route).
        # In production a missing provider is a failure, not a silent "code sent".
        if self.cfg.ALLOW_DEV_OTP or (not self.cfg.BREVO_API_KEY and self.cfg.NODE_ENV != "production"):
            return "dev"
        return "none"

    def verify_otp(self, email: str, code: str) -> dict[str, Any]:
        email = (email or "").strip().lower()
        code = (code or "").strip()
        if not EMAIL_RE.match(email) or not re.match(r"^\d{6}$", code):
            return {"ok": False, "error": "invalid input", "status": 400}
        row = self.db.get_otp(email)
        if row is None:
            return {"ok": False, "error": "no code requested", "status": 401}
        expires_at = row.get("expiresAt")
        if expires_at is not None:
            try:
                if hasattr(expires_at, "timestamp") and expires_at.timestamp() < time.time():
                    return {"ok": False, "error": "code expired", "status": 401}
            except (TypeError, ValueError):
                pass
        if int(row.get("attempts", 0)) >= 5:
            return {"ok": False, "error": "too many attempts", "status": 401}
        if not timing_safe_eq(row.get("codeHash", ""), self._code_hash(email, code)):
            self.db.increment_otp_attempts(email)
            return {"ok": False, "error": "wrong code", "status": 401}
        token = secrets.token_hex(32)
        if not self.db.save_session(token, email):
            # Do NOT burn the OTP or hand out a token that can never validate:
            # that is exactly the "log in, bounce back to login" loop.
            return {"ok": False, "error": "sign-in is temporarily unavailable, try again shortly",
                    "status": 503}
        self.db.delete_otp(email)
        self.db.upsert_email_user(email)
        return {"ok": True, "token": token, "email": email, "expiresAt": time.time() + 30 * 86400}

    def session_email(self, token: str | None) -> str | None:
        """Email for a valid session, None for an invalid one. Raises
        AuthBackendUnavailable when the session store cannot answer and there
        is no recently verified copy to fall back on."""
        if not token:
            return None
        now = time.monotonic()
        hit = self._session_cache.get(token)
        if hit and hit[0] > now:
            return hit[1]
        row, available = self.db.lookup_session(token)
        if not available:
            if hit and hit[2] > now:
                return hit[1]  # stale-while-error
            raise AuthBackendUnavailable("session store unavailable")
        email = row.get("email") if row else None
        if email:
            if len(self._session_cache) >= SESSION_CACHE_MAX:
                self._session_cache = {
                    t: v for t, v in self._session_cache.items() if v[2] > now
                }
                if len(self._session_cache) >= SESSION_CACHE_MAX:
                    self._session_cache.clear()
            self._session_cache[token] = (now + SESSION_CACHE_TTL_S, email,
                                          now + SESSION_CACHE_TTL_S + SESSION_STALE_GRACE_S)
        else:
            self._session_cache.pop(token, None)
        return email

    def logout(self, token: str | None) -> None:
        if token:
            self._session_cache.pop(token, None)
            self.db.delete_session(token)

    # ----------------------------------------------------- request policy
    def requires_credentials(self, method: str, path: str) -> bool:
        """Does this request need a valid credential? Pure and cheap (no I/O).

        Policy, ported from the Node `dashboardReadAuth`:
          * CORS preflight and everything outside /api (static dashboard,
            /health, /docs) is open.
          * The login flow and the EA bridge carry their own credentials.
          * GETs on PUBLIC_GET_PATHS are open iff PUBLIC_DASHBOARD_READ.
          * Everything else — every mutation, every non-listed read — needs a
            token, a session, .
        Fails closed: anything not explicitly open requires credentials.
        """
        if method == "OPTIONS":
            return False
        path = re.sub(r"/{2,}", "/", path)  # //api/x must not dodge the /api check
        if not path.startswith("/api/"):
            return False
        if path.startswith(AUTH_EXEMPT_PREFIXES) or path in AUTH_EXEMPT_PATHS:
            return False
        return not (
            method in ("GET", "HEAD")
            and self.cfg.PUBLIC_DASHBOARD_READ
            and path in PUBLIC_GET_PATHS
        )

    def authenticate(self, headers: Mapping[str, str]) -> str | None:
        """Validate the request's credential. Returns a stable identity key
        (a hash, safe to log) for the credential that *actually validated*, or
        None when there is none.

        The key is derived from what validated, never from headers that merely
        accompanied it: otherwise a caller holding one valid session could mint
        a fresh rate-limit bucket per request by varying a junk header. Session
        identities key on the user's email, so several devices share one bucket.
        May hit Mongo (session lookup) — call it off the event loop.
        """
        app_token = headers.get("x-app-token")
        if self.check_app_token(app_token):
            return fingerprint(f"app:{app_token}")
        auth_header = headers.get("authorization") or ""
        bearer = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else None
        if bearer and self.check_app_token(bearer):
            return fingerprint(f"app:{bearer}")
        email = self.session_email(headers.get("x-session-token") or bearer)
        return fingerprint(f"session:{email}") if email else None

    def has_valid_credentials(self, headers: Mapping[str, str]) -> bool:
        """Boolean form of authenticate(). May hit Mongo — call off the loop."""
        try:
            return self.authenticate(headers) is not None
        except AuthBackendUnavailable:
            return False

