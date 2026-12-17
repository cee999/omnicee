"""Mutating routes, exercised through the real app: the EA bridge, logout, login
error shape and outcome recording. Each test pins a defect that shipped."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.app import app
from config import reset_settings_cache
from services.auth import AuthService
from tests.test_auth import _StubDB

APP_TOKEN = "app-token-for-tests"
EA_SECRET = "ea-secret-for-tests-0123456789"
EA = {"x-ea-secret": EA_SECRET}
DASH = {"x-app-token": APP_TOKEN}


class FakeFeeds:
    def __init__(self) -> None:
        self.ticks: list[tuple[str, float, str, dict[str, Any]]] = []

    async def on_price(self, symbol, price, source, **kw):
        self.ticks.append((symbol, price, source, kw))

    async def stop(self) -> None: ...


class FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    async def emit(self, channel, payload):
        self.events.append((channel, payload))


class FakeEngine:
    def __init__(self) -> None:
        self.account_state = None
        self.synced: list[float] = []
        self.recorded: list[tuple[str, float]] = []
        self.bus = FakeBus()

    def sync_balance(self, balance): self.synced.append(balance)
    def record_outcome(self, outcome, pnl): self.recorded.append((outcome, pnl))
    def stop(self) -> None: ...


class FakeDB(_StubDB):
    def __init__(self) -> None:
        super().__init__()
        self.outcomes: list[dict] = []
        self.signals: dict[str, dict] = {}
        self.pushes: list[tuple[str, dict]] = []
        self.unpushed: list[tuple[str, str]] = []

    def get_signal(self, signal_id):
        return self.signals.get(signal_id)

    def save_outcome(self, doc):
        """First writer wins on signalId, like the real unique-index upsert."""
        for existing in self.outcomes:
            if existing["signalId"] == doc["signalId"]:
                return existing, False
        self.outcomes.append(doc)
        return doc, True

    def save_push_subscription(self, user, sub): self.pushes.append((user, sub))
    def remove_push_subscription(self, user, endpoint): self.unpushed.append((user, endpoint))


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("NODE_ENV", "test")
    monkeypatch.setenv("APP_ACCESS_TOKEN", APP_TOKEN)
    monkeypatch.setenv("EA_SECRET", EA_SECRET)
    monkeypatch.setenv("SYMBOLS", "EURUSD,XAUUSD,BTCUSDT")
    reset_settings_cache()
    with TestClient(app) as client:
        db, fm, engine = FakeDB(), FakeFeeds(), FakeEngine()
        auth = AuthService(app.state.settings, db)  # type: ignore[arg-type]
        for name, val in (("db", db), ("auth", auth), ("feed_manager", fm), ("engine", engine)):
            monkeypatch.setattr(app.state, name, val, raising=False)
        yield SimpleNamespace(c=client, db=db, fm=fm, engine=engine, auth=auth)
    reset_settings_cache()


# ================================================================== EA prices
def test_ea_ticks_in_the_eas_real_shape_reach_the_feed(env):
    body = {"prices": [
        {"symbol": "EURUSD", "bid": 1.1000, "ask": 1.1002, "timestamp": 1_800_000_000_000},
        {"symbol": "XAUUSD", "bid": 2650.10, "ask": 2650.60, "timestamp": 1_800_000_000_000},
    ]}
    r = env.c.post("/api/ea/prices", headers=EA, json=body)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "accepted": 2, "rejected": 0, "ignored": 0, "untrackedSymbols": []}
    (s1, p1, src1, kw1), (s2, p2, _, _) = env.fm.ticks
    assert (s1, src1) == ("EURUSD", "mt5_ea") and p1 == pytest.approx(1.1001)
    assert kw1 == {"bid": 1.1, "ask": 1.1002} and (s2, p2) == ("XAUUSD", pytest.approx(2650.35))


def test_bad_rows_are_skipped_and_counted_not_fatal(env):
    rows = [{"symbol": "EURUSD", "bid": 1.1, "ask": 1.1002}, "junk", {"symbol": "EURUSD"},
            {"symbol": "EURUSD", "bid": 1.2, "ask": 1.1}, {"symbol": "FAKE", "bid": 1.0},
            {"symbol": "eurusd", "bid": "x"}]
    r = env.c.post("/api/ea/prices", headers=EA, json={"prices": rows}).json()
    assert (r["accepted"], r["rejected"], r["untrackedSymbols"]) == (1, 5, ["FAKE"])
    assert len(env.fm.ticks) == 1


def test_batch_is_capped_and_the_overflow_is_reported(env):
    rows = [{"symbol": "EURUSD", "bid": 1.1 + i * 1e-5} for i in range(130)]
    r = env.c.post("/api/ea/prices", headers=EA, json={"prices": rows}).json()
    assert (r["accepted"], r["ignored"]) == (100, 30)


@pytest.mark.parametrize("body", [{}, {"prices": []}, {"prices": "x"}, [1, 2]])
def test_malformed_batch_is_a_422(env, body):
    assert env.c.post("/api/ea/prices", headers=EA, json=body).status_code == 422


@pytest.mark.parametrize("headers", [{}, {"x-ea-secret": "wrong"}])
def test_ea_auth_is_checked_before_the_body_is_looked_at(env, headers):
    # A bad body must not leak the payload shape to an unauthenticated caller.
    for route in ("/api/ea/prices", "/api/ea/balance"):
        r = env.c.post(route, headers=headers, json={"nonsense": True})
        assert r.status_code == 401, route
    assert env.c.get("/api/ea/signals", headers=headers).status_code == 401


# ================================================================ EA balance
def test_valid_balance_is_synced_and_unreported_figures_stay_null(env):
    r = env.c.post("/api/ea/balance", headers=EA, json={"balance": 25_000.5})
    assert r.status_code == 200 and r.json() == {"ok": True, "balance": 25_000.5}
    assert env.engine.synced == [25_000.5]
    st = env.engine.account_state
    assert st["equity"] is None and st["margin"] is None and st["freeMargin"] is None
    assert env.engine.bus.events[0][1]["equity"] is None


@pytest.mark.parametrize("raw", ['{"balance": NaN}', '{"balance": Infinity}', '{"balance": 0}',
                                 '{"balance": -1}', '{"balance": "nan"}', '{"balance": 1, "equity": NaN}'])
def test_non_finite_or_non_positive_balance_never_reaches_sizing(env, raw):
    r = env.c.post("/api/ea/balance", headers={**EA, "content-type": "application/json"}, content=raw)
    assert r.status_code == 422
    assert env.engine.synced == [] and env.engine.account_state is None


# ==================================================================== logout
def _login(env) -> str:
    env.db.sessions["tok-1"] = {"email": "ops@example.com",
                                "expiresAt": datetime.now() + timedelta(hours=1)}
    return "tok-1"


def test_logout_without_a_body_revokes_the_session(env):
    """The dashboard sends no body. It used to 422 and the session lived on."""
    tok = _login(env)
    assert env.auth.session_email(tok) == "ops@example.com"
    r = env.c.post("/api/auth/email/logout", headers={**DASH, "x-session-token": tok})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert tok not in env.db.sessions and env.auth.session_email(tok) is None


def test_logout_accepts_a_bearer_or_a_body_token(env):
    tok = _login(env)
    assert env.c.post("/api/auth/email/logout", headers={**DASH, "authorization": f"Bearer {tok}"}).status_code == 200
    assert tok not in env.db.sessions
    tok = _login(env)
    assert env.c.post("/api/auth/email/logout", headers=DASH, json={"token": tok}).status_code == 200
    assert tok not in env.db.sessions


def test_logout_with_only_an_app_token_is_a_harmless_noop(env):
    assert env.c.post("/api/auth/email/logout", headers=DASH).json() == {"ok": True}


# ============================================================ login responses
def test_failed_email_delivery_reaches_the_login_screen_as_error(env, monkeypatch):
    """The UI reads ``data.error``; ``HTTPException`` sent ``{detail}`` instead."""
    monkeypatch.setattr(env.auth, "request_otp",
                        lambda email, ip: {"ok": False, "error": "email delivery failed", "status": 502})
    r = env.c.post("/api/auth/email/request", json={"email": "ops@example.com"})
    assert r.status_code == 502
    assert r.json() == {"ok": False, "error": "email delivery failed"}


def test_wrong_code_reports_the_real_reason(env, monkeypatch):
    monkeypatch.setattr(env.auth, "verify_otp",
                        lambda email, code: {"ok": False, "error": "wrong code", "status": 401})
    r = env.c.post("/api/auth/email/verify", json={"email": "ops@example.com", "code": "000000"})
    assert r.status_code == 401 and r.json() == {"ok": False, "error": "wrong code"}


@pytest.mark.parametrize("route,body", [
    ("/api/auth/email/request", {}), ("/api/auth/email/request", {"email": ""}),
    ("/api/auth/email/request", {"email": ["a@b.co"]}), ("/api/auth/email/verify", {"email": "a@b.co"}),
    ("/api/auth/email/verify", {"email": "a@b.co", "code": "x" * 40}),
])
def test_malformed_login_bodies_are_422(env, route, body):
    assert env.c.post(route, json=body).status_code == 422


# ================================================================== outcomes
def test_outcome_is_recorded_once_and_feeds_the_engine(env):
    r = env.c.post("/api/outcomes", headers=DASH,
                   json={"signalId": "sig-1", "outcome": "win", "pnlPct": 1.5})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert env.db.outcomes == [{"signalId": "sig-1", "outcome": "WIN", "pnlPct": 1.5}]
    assert env.engine.recorded == [("WIN", 1.5)]


@pytest.mark.parametrize("raw", ['{"signalId":"s","outcome":"WIN","pnlPct":"abc"}',
                                 '{"signalId":"s","outcome":"WIN","pnlPct":NaN}',
                                 '{"signalId":"s","outcome":"WIN","pnlPct":Infinity}'])
def test_a_rejected_outcome_leaves_nothing_behind(env, raw):
    """It used to save the outcome and only then 422 on pnlPct, so a retry duplicated it."""
    r = env.c.post("/api/outcomes", headers={**DASH, "content-type": "application/json"}, content=raw)
    assert r.status_code == 422
    assert env.db.outcomes == [] and env.engine.recorded == []


def test_a_repeated_outcome_is_acknowledged_but_not_counted_twice(env):
    body = {"signalId": "sig-1", "outcome": "LOSS", "pnlPct": -1.0}
    first = env.c.post("/api/outcomes", headers=DASH, json=body)
    again = env.c.post("/api/outcomes", headers=DASH, json=body)
    assert first.status_code == again.status_code == 200
    assert "duplicate" not in first.json() and again.json()["duplicate"] is True
    assert env.engine.recorded == [("LOSS", -1.0)]          # one loss, not two


def test_a_conflicting_outcome_is_refused_and_changes_nothing(env):
    env.c.post("/api/outcomes", headers=DASH, json={"signalId": "sig-1", "outcome": "WIN"})
    r = env.c.post("/api/outcomes", headers=DASH, json={"signalId": "sig-1", "outcome": "LOSS"})
    assert r.status_code == 409 and "already recorded as WIN" in r.json()["detail"]
    assert [o["outcome"] for o in env.db.outcomes] == ["WIN"]
    assert env.engine.recorded == [("WIN", 0.0)]


def test_outcome_copies_symbol_and_score_from_the_signal(env):
    env.db.signals["sig-9"] = {"id": "sig-9", "symbol": "XAUUSD",
                               "consensus": {"rawScore": -0.62}}
    env.c.post("/api/outcomes", headers=DASH,
               json={"signalId": "sig-9", "outcome": "WIN", "pnlR": 1.8})
    assert env.db.outcomes == [{"signalId": "sig-9", "outcome": "WIN", "pnlR": 1.8,
                                "symbol": "XAUUSD", "rawScore": -0.62}]


def test_outcome_for_an_unknown_signal_is_recorded_without_invented_fields(env):
    env.c.post("/api/outcomes", headers=DASH, json={"signalId": "ghost", "outcome": "LOSS"})
    assert env.db.outcomes == [{"signalId": "ghost", "outcome": "LOSS"}]
    assert env.engine.recorded == [("LOSS", 0.0)]


def test_non_finite_pnl_r_is_rejected(env):
    r = env.c.post("/api/outcomes", headers={**DASH, "content-type": "application/json"},
                   content='{"signalId":"s","outcome":"WIN","pnlR":Infinity}')
    assert r.status_code == 422 and env.db.outcomes == []
    assert any("pnlR" in e["loc"] for e in r.json()["detail"])


@pytest.mark.parametrize("body,field", [
    ({"outcome": "LOSS", "pnlPct": 1.0}, "pnlPct"),
    ({"outcome": "WIN", "pnlPct": -0.5}, "pnlPct"),
    ({"outcome": "LOSS", "pnlR": 2.0}, "pnlR"),
    ({"outcome": "WIN", "pnlR": -1.0}, "pnlR"),
    ({"outcome": "LOSS", "pnlPct": -1.0, "pnlR": 1.0}, "pnlR"),
])
def test_an_outcome_whose_result_contradicts_its_sign_is_refused_and_leaves_nothing(env, body, field):
    r = env.c.post("/api/outcomes", headers=DASH, json={"signalId": "sig-x", **body})
    assert r.status_code == 422 and field in r.text
    assert env.db.outcomes == [] and env.engine.recorded == []


@pytest.mark.parametrize("body", [
    {"outcome": "WIN", "pnlPct": 2.0, "pnlR": 1.5}, {"outcome": "LOSS", "pnlPct": -1.0, "pnlR": -1.0},
    {"outcome": "WIN", "pnlPct": 0.0}, {"outcome": "LOSS", "pnlPct": 0.0},
    {"outcome": "BE", "pnlPct": -0.05}, {"outcome": "BE", "pnlPct": 0.05},
])
def test_consistent_outcomes_are_accepted(env, body):
    assert env.c.post("/api/outcomes", headers=DASH, json={"signalId": "sig-y", **body}).status_code == 200


@pytest.mark.parametrize("outcome", ["WIN", "LOSS"])
def test_a_result_without_pnl_pct_says_the_loss_limits_were_not_updated(env, outcome):
    r = env.c.post("/api/outcomes", headers=DASH, json={"signalId": "sig-w", "outcome": outcome})
    assert r.status_code == 200 and "loss limits were not updated" in r.json()["warning"]


@pytest.mark.parametrize("body", [
    {"outcome": "WIN", "pnlPct": 1.0}, {"outcome": "LOSS", "pnlPct": -1.0}, {"outcome": "BE"},
])
def test_no_warning_when_pnl_pct_was_supplied_or_the_trade_was_break_even(env, body):
    r = env.c.post("/api/outcomes", headers=DASH, json={"signalId": "sig-n", **body})
    assert "warning" not in r.json()


def test_outcome_without_pnl_moves_only_the_counts(env):
    env.c.post("/api/outcomes", headers=DASH, json={"signalId": "s", "outcome": "LOSS"})
    assert env.engine.recorded == [("LOSS", 0.0)]


# ===================================================================== push
SUB = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "k1", "auth": "k2"}}


def test_push_subscribe_stores_the_normalised_subscription(env):
    r = env.c.post("/api/push/subscribe", headers=DASH,
                   json={"subscription": {**SUB, "expirationTime": None, "junk": 1}})
    assert r.status_code == 200
    assert env.db.pushes == [("shared", SUB)]


def test_push_subscribe_rejects_insecure_endpoints(env):
    r = env.c.post("/api/push/subscribe", headers=DASH,
                   json={"subscription": {**SUB, "endpoint": "http://push.example/abc"}})
    assert r.status_code == 422 and env.db.pushes == []


def test_push_unsubscribe(env):
    assert env.c.post("/api/push/unsubscribe", headers=DASH, json={"endpoint": SUB["endpoint"]}).status_code == 200
    assert env.db.unpushed == [("shared", SUB["endpoint"])]
    assert env.c.post("/api/push/unsubscribe", headers=DASH, json={"endpoint": ""}).status_code == 422


# ========================================================== validation errors
def test_validation_errors_do_not_echo_the_rejected_input(env):
    r = env.c.post("/api/auth/email/verify",
                   json={"email": "a@b.co", "code": "hunter2-secret-" + "x" * 40})
    assert r.status_code == 422
    assert "hunter2-secret" not in r.text
    detail = r.json()["detail"]
    assert detail and set(detail[0]) == {"loc", "msg", "type"} and detail[0]["loc"][-1] == "code"
