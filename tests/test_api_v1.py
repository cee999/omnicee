"""/api/v1 end to end: auth separation, typed responses, honesty about missing
data, per-client rate limits, and the owner-only key admin."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from api.app import app
from config import reset_settings_cache
from services.apikeys import ApiKeyService
from services.auth import AuthService
from tests.test_apikeys import Store as KeyStore
from tests.test_auth import _StubDB

OWNER = "owner-token-for-tests"


class FakeDB(KeyStore):
    """Key store + signal store in one object, like the real Database."""

    def __init__(self) -> None:
        super().__init__()
        self.signals: list[dict] = []

    def get_signals_checked(self, symbol=None, limit=200, since_ms=None):
        if not self.reachable:
            return False, []
        rows = [s for s in self.signals
                if (not symbol or s["symbol"] == symbol.upper())
                and (since_ms is None or s["timestamp"] > since_ms)]
        return True, sorted(rows, key=lambda s: -s["timestamp"])[:limit]


class FakeFM:
    def __init__(self, rows):
        self.rows = rows

    def snapshot_rows(self):
        return self.rows


def sig(i: int, symbol="EURUSD", ts=None):
    return {"id": f"sig-{i}", "symbol": symbol, "timeframe": "M15", "action": "LONG",
            "state": "validated", "score": {"final": 80.0, "grade": "B"}, "confidence": None,
            "regime": "TRENDING", "entry": {"midPoint": 1.1}, "stopLoss": {"price": 1.095},
            "targets": [{"price": 1.11, "rr": 2.0, "closePct": 100}],
            "timestamp": ts if ts is not None else int(time.time() * 1000) - i * 1000}


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setenv("NODE_ENV", "test")
    monkeypatch.setenv("APP_ACCESS_TOKEN", OWNER)
    monkeypatch.setenv("SYMBOLS", "EURUSD,GBPUSD,XAUUSD")
    reset_settings_cache()
    with TestClient(app) as c:
        real = (c.app.state.db, c.app.state.apikeys, c.app.state.auth,
                c.app.state.settings, getattr(c.app.state, "feed_manager", None))
        db = FakeDB()
        c.app.state.db = db
        c.app.state.apikeys = ApiKeyService(db)
        now = int(time.time() * 1000)
        c.app.state.feed_manager = FakeFM({
            "EURUSD": {"price": 1.1, "source": "mt5", "atMs": now - 1_000},
            "GBPUSD": {"price": 1.3, "source": "deriv", "atMs": now - 10 * 60_000},
        })
        yield c, db
        # Put the real objects back so the app's own shutdown runs against them.
        (c.app.state.db, c.app.state.apikeys, c.app.state.auth,
         c.app.state.settings, c.app.state.feed_manager) = real
    reset_settings_cache()


def make_key(c, name="Acme"):
    return c.app.state.apikeys.create(name)["apiKey"]


def H(key):
    return {"x-api-key": key}


# ------------------------------------------------------------------- auth
def test_every_v1_route_rejects_unauthenticated_requests(ctx):
    """Fail-closed guard: a route added to /api/v1 without the key dependency
    fails here instead of shipping open (the prefix is exempt from dashboard auth)."""
    c, _ = ctx
    paths = [p for p in app.openapi()["paths"] if p.startswith("/api/v1")]
    assert len(paths) >= 3
    for p in paths:
        r = c.get(p)
        assert r.status_code == 401, p
        body = r.json()
        assert body["error"] == "invalid_api_key" and body["requestId"]
        assert r.headers["www-authenticate"] == "Bearer"


def test_dashboard_credentials_do_not_grant_api_access(ctx):
    c, _ = ctx
    assert c.get("/api/v1/signals", headers={"x-app-token": OWNER}).status_code == 401
    assert c.get("/api/v1/signals", headers={"authorization": f"Bearer {OWNER}"}).status_code == 401


def test_api_key_does_not_open_dashboard_routes(ctx):
    c, _ = ctx
    key = make_key(c)
    assert c.get("/api/stats", headers=H(key)).status_code == 401


def test_key_accepted_as_header_or_bearer(ctx):
    c, _ = ctx
    key = make_key(c)
    assert c.get("/api/v1/status", headers=H(key)).status_code == 200
    assert c.get("/api/v1/status", headers={"authorization": f"Bearer {key}"}).status_code == 200


def test_revoked_key_is_rejected(ctx):
    c, _ = ctx
    key = make_key(c)
    assert c.get("/api/v1/status", headers=H(key)).status_code == 200
    kid = key.split("_")[1]
    assert c.app.state.apikeys.revoke(kid)
    assert c.get("/api/v1/status", headers=H(key)).status_code == 401


def test_key_store_outage_is_503_not_401(ctx):
    c, db = ctx
    key = make_key(c)
    db.reachable = False
    c.app.state.apikeys._cache.clear()
    r = c.get("/api/v1/status", headers=H(key))
    assert r.status_code == 503 and r.json()["error"] == "key_store_unavailable"


# ---------------------------------------------------------------- signals
def test_signals_are_typed_camelcase_and_newest_first(ctx):
    c, db = ctx
    db.signals = [sig(3), sig(1), sig(2)]
    r = c.get("/api/v1/signals", headers=H(make_key(c)))
    assert r.status_code == 200
    body = r.json()
    assert body["apiVersion"] == "v1" and body["dataAvailable"] is True and body["count"] == 3
    assert [s["id"] for s in body["signals"]] == ["sig-1", "sig-2", "sig-3"]
    s = body["signals"][0]
    assert s["side"] == "LONG" and s["confidenceBasis"] == "uncalibrated" and s["confidence"] is None
    assert s["stopLoss"] == 1.095 and s["riskReward"] == 2.0 and s["dataQuality"] == []
    assert "stop_loss" not in s and s["ageMs"] >= 0


def test_empty_vs_unreachable_store_are_distinguishable(ctx):
    c, db = ctx
    key = make_key(c)
    empty = c.get("/api/v1/signals", headers=H(key)).json()
    assert empty["dataAvailable"] is True and empty["count"] == 0
    db.reachable = False
    down = c.get("/api/v1/signals", headers=H(key)).json()
    assert down["dataAvailable"] is False and down["count"] == 0


def test_signals_filters(ctx):
    c, db = ctx
    now = int(time.time() * 1000)
    db.signals = [sig(1, "EURUSD", now - 5000), sig(2, "GBPUSD", now - 4000), sig(3, "EURUSD", now - 1000)]
    key = make_key(c)
    assert {s["id"] for s in c.get("/api/v1/signals?symbol=eurusd", headers=H(key)).json()["signals"]} \
        == {"sig-1", "sig-3"}
    since = c.get(f"/api/v1/signals?since={now - 4500}", headers=H(key)).json()
    assert {s["id"] for s in since["signals"]} == {"sig-2", "sig-3"}
    assert c.get("/api/v1/signals?limit=1", headers=H(key)).json()["count"] == 1


@pytest.mark.parametrize("qs", ["limit=0", "limit=201", "limit=abc", "since=-1",
                                "symbol=EUR USD", "symbol=%24ne", "symbol=" + "A" * 25])
def test_invalid_query_parameters_are_422(ctx, qs):
    c, _ = ctx
    assert c.get(f"/api/v1/signals?{qs}", headers=H(make_key(c))).status_code == 422


def test_a_corrupt_stored_document_does_not_break_the_feed(ctx):
    c, db = ctx
    bad = sig(2)
    bad["action"] = "???"
    db.signals = [sig(1), bad]
    body = c.get("/api/v1/signals", headers=H(make_key(c))).json()
    assert body["count"] == 1 and body["signals"][0]["id"] == "sig-1"


# ----------------------------------------------------------------- market
def test_market_reports_live_stale_and_no_data_explicitly(ctx):
    c, _ = ctx
    body = c.get("/api/v1/market", headers=H(make_key(c))).json()
    by = {q["symbol"]: q for q in body["quotes"]}
    assert by["EURUSD"]["status"] == "live" and by["EURUSD"]["price"] == 1.1
    assert by["GBPUSD"]["status"] == "stale" and by["GBPUSD"]["ageMs"] >= 600_000
    # marketOpen depends on the wall clock (weekend vs weekday); everything else is fixed.
    assert by["XAUUSD"].pop("marketOpen") in (True, False)
    assert by["XAUUSD"] == {"symbol": "XAUUSD", "status": "no_data", "price": None, "bid": None,
                            "ask": None, "source": None, "receivedAt": None, "ageMs": None,
                            "closureExplainsAge": False}
    assert (body["liveCount"], body["staleCount"], body["noDataCount"]) == (1, 1, 1)


def test_market_symbol_selection_and_validation(ctx):
    c, _ = ctx
    key = make_key(c)
    ok = c.get("/api/v1/market?symbols=eurusd", headers=H(key)).json()
    assert [q["symbol"] for q in ok["quotes"]] == ["EURUSD"]
    for bad in ("symbols=%24ne", "symbols=EUR USD", "symbols=" + ",".join(f"S{i}" for i in range(51))):
        r = c.get(f"/api/v1/market?{bad}", headers=H(key))
        assert r.status_code == 422 and r.json()["error"] == "invalid_symbols"


def test_market_with_no_feed_manager_is_all_no_data_not_an_error(ctx):
    c, _ = ctx
    c.app.state.feed_manager = None
    body = c.get("/api/v1/market", headers=H(make_key(c))).json()
    assert body["noDataCount"] == 3 and body["liveCount"] == 0


def test_status_summarises_data_health(ctx):
    c, db = ctx
    key = make_key(c)
    body = c.get("/api/v1/status", headers=H(key)).json()
    assert body["symbolsTotal"] == 3 and body["symbolsLive"] == 1
    # XAUUSD has no data and is never excused by a closure; GBPUSD (10 min old) is excused
    # only inside a ~8 min window after the Friday close, so the count is 1 or 2 -- never 0.
    assert body["symbolsStaleUnexplained"] in (1, 2)
    assert body["signalStoreAvailable"] is True and body["maxPriceAgeMs"] == 90_000
    db.reachable = False
    assert c.get("/api/v1/status", headers=H(key)).json()["signalStoreAvailable"] is False


# ----------------------------------------------------------- rate limiting
def test_rate_limit_is_per_key_with_retry_after(ctx, monkeypatch):
    c, _ = ctx
    c.app.state.settings = c.app.state.settings.model_copy(update={"RATE_LIMIT_CLIENT_PER_MIN": 3})
    a, b = make_key(c, "a"), make_key(c, "b")
    codes = [c.get("/api/v1/status", headers=H(a)).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    r = c.get("/api/v1/status", headers=H(a))
    assert r.json()["error"] == "rate_limited" and int(r.headers["retry-after"]) >= 1
    assert c.get("/api/v1/status", headers=H(b)).status_code == 200       # other client unaffected


def test_allowed_responses_advertise_the_budget(ctx):
    c, _ = ctx
    r = c.get("/api/v1/status", headers=H(make_key(c)))
    assert r.headers["x-ratelimit-limit"] == "300" and int(r.headers["x-ratelimit-remaining"]) == 299


def test_invented_keys_cannot_mint_rate_limit_buckets(ctx):
    c, _ = ctx
    n_before = len(c.app.state.limiter)
    for i in range(20):
        assert c.get("/api/v1/status", headers=H(f"omk_{i:08x}_" + "0" * 64)).status_code == 401
    # Only the per-IP bucket may have been created, never one per invented key.
    assert len(c.app.state.limiter) <= n_before + 1


# ------------------------------------------------------------------ admin
def test_admin_requires_the_owner_token_not_just_any_login(ctx):
    c, _ = ctx
    assert c.post("/api/admin/api-keys", json={"name": "x"}).status_code == 401
    stub = _StubDB()
    stub.save_session("sess-token", "someone@example.com")
    c.app.state.auth = AuthService(c.app.state.settings, stub)
    r = c.post("/api/admin/api-keys", json={"name": "x"}, headers={"x-session-token": "sess-token"})
    assert r.status_code == 403            # signed in, but not the owner


def test_admin_key_lifecycle(ctx):
    c, _ = ctx
    owner = {"x-app-token": OWNER}
    r = c.post("/api/admin/api-keys", json={"name": "Acme Bank"}, headers=owner)
    assert r.status_code == 201
    created = r.json()
    assert created["apiKey"].startswith("omk_") and created["name"] == "Acme Bank"

    assert c.get("/api/v1/status", headers=H(created["apiKey"])).status_code == 200

    listed = c.get("/api/admin/api-keys", headers=owner).json()["keys"]
    assert [k["keyId"] for k in listed] == [created["keyId"]]
    assert "apiKey" not in listed[0] and "hash" not in listed[0] and listed[0]["revokedAt"] is None

    assert c.delete(f"/api/admin/api-keys/{created['keyId']}", headers=owner).status_code == 204
    assert c.get("/api/v1/status", headers=H(created["apiKey"])).status_code == 401
    assert c.delete(f"/api/admin/api-keys/{created['keyId']}", headers=owner).status_code == 404


@pytest.mark.parametrize("body", [{}, {"name": ""}, {"name": "x" * 65}, {"name": "a", "extra": 1},
                                  {"name": "bad\nname"}])
def test_admin_rejects_bad_create_requests(ctx, body):
    c, _ = ctx
    assert c.post("/api/admin/api-keys", json=body, headers={"x-app-token": OWNER}).status_code == 422


def test_admin_bad_key_id_and_store_outage(ctx):
    c, db = ctx
    owner = {"x-app-token": OWNER}
    assert c.delete("/api/admin/api-keys/NOT-HEX", headers=owner).status_code == 422
    db.reachable = False
    assert c.post("/api/admin/api-keys", json={"name": "x"}, headers=owner).status_code == 503
    assert c.get("/api/admin/api-keys", headers=owner).status_code == 503
