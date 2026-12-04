"""Rate limiting: bucket maths, route tiers, spoof-resistant client IP, and the
middleware wiring (429 + Retry-After, identity keying, exemptions)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.app import app
from config import reset_settings_cache
from services.ratelimit import RateLimiter, Tier, classify, client_ip, fingerprint

TOKEN = "app-token-for-tests"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


# ------------------------------------------------------------ bucket maths
def test_burst_up_to_limit_then_deny():
    rl = RateLimiter(clock=Clock())
    results = [rl.hit("k", 5) for _ in range(6)]
    assert [r.allowed for r in results] == [True] * 5 + [False]
    assert results[0].remaining == 4 and results[4].remaining == 0
    assert results[5].retry_after_s > 0


def test_retry_after_is_honest_and_refill_restores_access():
    clock = Clock()
    rl = RateLimiter(clock=clock)
    for _ in range(60):
        assert rl.hit("k", 60).allowed          # 60/min = 1 token per second
    denied = rl.hit("k", 60)
    assert not denied.allowed and denied.retry_after_s == pytest.approx(1.0, abs=0.01)
    clock.t += denied.retry_after_s
    assert rl.hit("k", 60).allowed              # waiting exactly Retry-After works
    assert not rl.hit("k", 60).allowed


def test_refill_never_exceeds_capacity():
    clock = Clock()
    rl = RateLimiter(clock=clock)
    rl.hit("k", 5)
    clock.t += 10_000
    got = [rl.hit("k", 5).allowed for _ in range(7)]
    assert got == [True] * 5 + [False] * 2


def test_keys_are_independent():
    rl = RateLimiter(clock=Clock())
    for _ in range(3):
        rl.hit("a", 3)
    assert not rl.hit("a", 3).allowed
    assert rl.hit("b", 3).allowed


def test_denial_logs_once_per_minute_not_per_request():
    clock = Clock()
    rl = RateLimiter(clock=clock)
    rl.hit("k", 1)
    flags = [rl.hit("k", 1).should_log for _ in range(5)]
    assert flags == [True, False, False, False, False]
    clock.t += 61
    rl.hit("k", 1)  # consumes the refilled token
    assert rl.hit("k", 1).should_log is True


def test_memory_is_bounded_under_a_flood_of_distinct_keys():
    clock = Clock()
    rl = RateLimiter(clock=clock, max_keys=100)
    for i in range(10_000):
        rl.hit(f"ip:{i}", 10)
    assert len(rl) <= 100


def test_idle_buckets_are_dropped_before_live_ones_are_evicted():
    clock = Clock()
    rl = RateLimiter(clock=clock, max_keys=10)
    for i in range(10):
        rl.hit(f"old:{i}", 10)
    clock.t += 120                      # all idle -> full again -> lossless to drop
    rl.hit("fresh", 10)
    assert len(rl) == 1


def test_invalid_arguments_are_rejected():
    with pytest.raises(ValueError):
        RateLimiter(max_keys=0)
    with pytest.raises(ValueError):
        RateLimiter().hit("k", 0)


# ---------------------------------------------------------- route tiering
@pytest.mark.parametrize("method,path,tier", [
    ("GET", "/api/signals", Tier.READ),
    ("HEAD", "/api/signals", Tier.READ),
    ("POST", "/api/outcomes", Tier.WRITE),
    ("DELETE", "/api/anything", Tier.WRITE),
    ("POST", "/api/auth/email/request", Tier.AUTH),
    ("POST", "/api/ea/heartbeat", Tier.EA),
    ("GET", "//api/signals", Tier.READ),          # slash trick must not dodge /api
    ("GET", "/api/unknown-future-route", Tier.READ),  # unknown -> limited, not exempt
    ("OPTIONS", "/api/signals", None),             # CORS preflight
    ("GET", "/health", None),
    ("GET", "/", None),
    ("GET", "/assets/app.js", None),
    ("GET", "/api/socket-health", None),
])
def test_classify(method, path, tier):
    assert classify(method, path) is tier


# ----------------------------------------------------- client IP resolution
def test_client_ip_uses_the_entry_our_proxy_appended_not_the_client_supplied_one():
    # Attacker sends "X-Forwarded-For: 6.6.6.6"; our single trusted proxy appends the real peer.
    assert client_ip("6.6.6.6, 203.0.113.9", "10.0.0.1", 1) == "203.0.113.9"


def test_client_ip_two_trusted_hops():
    assert client_ip("6.6.6.6, 203.0.113.9, 172.16.0.4", "10.0.0.1", 2) == "203.0.113.9"


def test_client_ip_falls_back_to_peer_when_chain_shorter_than_trusted_hops():
    assert client_ip("203.0.113.9", "10.0.0.1", 2) == "10.0.0.1"


@pytest.mark.parametrize("xff", [None, "", "not-an-ip", "   ,  "])
def test_client_ip_falls_back_to_peer_on_missing_or_garbage_header(xff):
    assert client_ip(xff, "198.51.100.7", 1) == "198.51.100.7"


def test_client_ip_zero_hops_ignores_the_header_entirely():
    assert client_ip("203.0.113.9", "198.51.100.7", 0) == "198.51.100.7"


def test_client_ip_unknown_when_nothing_usable():
    assert client_ip(None, None, 1) == "unknown"
    assert client_ip("junk", "also-junk", 1) == "unknown"


def test_client_ip_buckets_ipv6_by_slash_64():
    a = client_ip(None, "2001:db8:1:2:aaaa:bbbb:cccc:dddd", 1)
    b = client_ip(None, "2001:db8:1:2:1111:2222:3333:4444", 1)
    c = client_ip(None, "2001:db8:1:3::1", 1)
    assert a == b and a != c and a.endswith("/64")


def test_fingerprint_is_stable_and_not_the_secret():
    assert fingerprint("s") == fingerprint("s") != fingerprint("t")
    assert fingerprint("s") != "s" and len(fingerprint("s")) == 16


# --------------------------------------------- middleware (integration)
def _client(monkeypatch, **env):
    monkeypatch.setenv("NODE_ENV", "test")
    monkeypatch.setenv("APP_ACCESS_TOKEN", TOKEN)
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    reset_settings_cache()
    return TestClient(app)


@pytest.fixture(autouse=True)
def _reset_settings():
    yield
    reset_settings_cache()


def _xff(ip: str) -> dict[str, str]:
    return {"x-forwarded-for": ip}


def test_login_route_is_limited_per_ip_with_retry_after(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_AUTH_PER_MIN=3) as c:
        codes = [c.post("/api/auth/email/request", json={"email": "x"},
                        headers=_xff("203.0.113.1")).status_code for _ in range(5)]
        assert codes[:3] != [429] * 3 and 429 not in codes[:3]
        assert codes[3:] == [429, 429]
        r = c.post("/api/auth/email/request", json={"email": "x"}, headers=_xff("203.0.113.1"))
        assert r.status_code == 429
        assert int(r.headers["retry-after"]) >= 1
        assert r.json()["error"] == "rate limit exceeded"
        assert "x-request-id" in r.headers            # 429s still get request context
        # A different client is unaffected.
        other = c.post("/api/auth/email/request", json={"email": "x"}, headers=_xff("203.0.113.2"))
        assert other.status_code != 429


def test_spoofed_leftmost_forwarded_for_does_not_buy_a_fresh_bucket(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_AUTH_PER_MIN=2) as c:
        statuses = [c.post("/api/auth/email/request", json={"email": "x"},
                           headers=_xff(f"{i}.{i}.{i}.{i}, 203.0.113.9")).status_code
                    for i in range(1, 6)]
        assert statuses[2:] == [429, 429, 429]


def test_authenticated_reads_are_limited_per_identity_not_per_ip(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_READ_PER_MIN=3) as c:
        auth = {"x-app-token": TOKEN}
        got = [c.get("/api/market", headers={**auth, **_xff(f"203.0.113.{i}")}).status_code
               for i in range(1, 6)]                       # five different IPs, one identity
        assert 429 not in got[:3] and got[3:] == [429, 429]


def test_junk_headers_cannot_mint_a_fresh_identity_bucket(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_READ_PER_MIN=2) as c:
        got = [c.get("/api/market", headers={"x-app-token": TOKEN,
                                              "x-session-token": f"junk-{i}"}).status_code
               for i in range(5)]
        assert got[2:] == [429, 429, 429]


def test_unauthenticated_requests_never_reach_the_identity_bucket(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_READ_PER_MIN=1) as c:
        got = [c.get("/api/market", headers=_xff("203.0.113.7")).status_code for _ in range(4)]
        assert got == [401, 401, 401, 401]   # rejected by auth, not throttled as a 429


def test_preauth_ip_flood_guard_trips_before_authentication(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_IP_PER_MIN=2) as c:
        got = [c.get("/api/market", headers=_xff("203.0.113.8")).status_code for _ in range(4)]
        assert got == [401, 401, 429, 429]


def test_writes_use_the_stricter_write_limit(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_WRITE_PER_MIN=2, RATE_LIMIT_READ_PER_MIN=100) as c:
        h = {"x-app-token": TOKEN}
        w = [c.post("/api/alerts/test", json={}, headers=h).status_code for _ in range(4)]
        assert w[2:] == [429, 429]
        assert c.get("/api/market", headers=h).status_code != 429   # reads unaffected


def test_allowed_responses_advertise_remaining_budget(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_READ_PER_MIN=10) as c:
        r = c.get("/api/market", headers={"x-app-token": TOKEN})
        assert r.headers["x-ratelimit-limit"] == "10"
        assert int(r.headers["x-ratelimit-remaining"]) == 9


def test_health_and_static_are_never_limited(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_IP_PER_MIN=1, RATE_LIMIT_READ_PER_MIN=1) as c:
        assert all(c.get("/health").status_code == 200 for _ in range(10))
        assert "x-ratelimit-limit" not in c.get("/health").headers


def test_kill_switch_disables_limiting(monkeypatch):
    with _client(monkeypatch, RATE_LIMIT_ENABLED="false", RATE_LIMIT_AUTH_PER_MIN=1) as c:
        got = [c.post("/api/auth/email/request", json={"email": "x"}).status_code
               for _ in range(5)]
        assert 429 not in got


def test_default_read_budget_survives_several_dashboard_tabs():
    """Guard for the original trap: a 120/min cap locked out a single busy tab."""
    from config import Settings
    cfg = Settings(NODE_ENV="test")
    tab_req_per_min = 105  # measured: 2 fast calls/2.5 s + ~17 slow calls/20 s + health
    assert 4 * tab_req_per_min <= cfg.RATE_LIMIT_READ_PER_MIN
