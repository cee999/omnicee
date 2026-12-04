"""Request rate limiting: token buckets, route tiers, and client-IP resolution.

Everything here is pure (no I/O, injectable clock) so the behaviour that
protects the service is unit-testable without a server.

Why token buckets: a dashboard polls in bursts (about 20 endpoints per
refresh). A bucket of ``limit`` tokens refilled at ``limit / 60`` per second
absorbs a burst and still enforces the per-minute average, where a fixed
window would reject the second half of a legitimate refresh.

Memory is bounded: idle buckets are dropped (a bucket idle for 60 s is full,
so dropping it changes nothing) and, under a many-address flood, the
least-recently-used buckets are evicted first.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "Decision",
    "RateLimiter",
    "Tier",
    "classify",
    "client_ip",
    "fingerprint",
]

_LOG_INTERVAL_S = 60.0  # at most one "rate limited" log line per key per minute


class Tier(str, Enum):
    EA = "ea"        # MT5 Expert Advisor bridge, keyed by IP, has its own secret
    AUTH = "auth"    # login / OTP, keyed by IP (no identity exists yet)
    CLIENT = "client"  # /api/v1 institutional API: IP guard here, per-key limit after key check
    WRITE = "write"  # any mutation, keyed by identity
    READ = "read"    # everything else under /api, keyed by identity


def classify(method: str, path: str) -> Tier | None:
    """Which limit applies to this request, or ``None`` when exempt.

    Exempt: CORS preflight, and everything outside ``/api/`` (health probe,
    static dashboard, docs, Socket.IO). Fails toward *limiting*: an unknown
    ``/api`` route is treated as READ or WRITE, never exempt.
    """
    if method == "OPTIONS":
        return None
    path = re.sub(r"/{2,}", "/", path)  # //api/x must not dodge the /api check
    if not path.startswith("/api/") or path == "/api/socket-health":
        return None
    if path.startswith("/api/ea/"):
        return Tier.EA
    if path.startswith("/api/auth/"):
        return Tier.AUTH
    if path.startswith("/api/v1/"):
        return Tier.CLIENT
    if method in ("GET", "HEAD"):
        return Tier.READ
    return Tier.WRITE


def client_ip(x_forwarded_for: str | None, peer: str | None, trusted_hops: int) -> str:
    """Best-effort real client address, safe against header spoofing.

    ``X-Forwarded-For`` is ``client, proxy1, proxy2``. Each trusted proxy
    appends the address it received the request from, so the entry
    ``trusted_hops`` from the *right* is the one our own infrastructure
    observed. Anything to its left is client-supplied and is ignored (taking
    the leftmost value would let any caller pick their own rate-limit key).

    Falls back to the socket peer when the header is absent, shorter than the
    trusted chain, or not a valid address. IPv6 clients are bucketed by /64,
    since a single host controls a whole /64 and could otherwise rotate
    addresses to dodge the limit.
    """
    candidate: str | None = None
    if trusted_hops > 0 and x_forwarded_for:
        parts = [p.strip() for p in x_forwarded_for.split(",") if p.strip()]
        if len(parts) >= trusted_hops:
            candidate = parts[-trusted_hops]
    for raw in (candidate, peer):
        if not raw:
            continue
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if isinstance(addr, ipaddress.IPv6Address):
            return str(ipaddress.ip_network(f"{addr}/64", strict=False).network_address) + "/64"
        return str(addr)
    return "unknown"


def fingerprint(secret: str) -> str:
    """Stable, non-reversible bucket key for a credential (never log the raw token)."""
    return hashlib.sha256(secret.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    limit: int            # requests per minute for this bucket
    remaining: int        # whole requests left right now
    retry_after_s: float  # 0 when allowed
    should_log: bool = False  # True for the first denial in a while (log-spam guard)


class _Bucket:
    __slots__ = ("last", "last_log", "tokens")

    def __init__(self, tokens: float, now: float) -> None:
        self.tokens = tokens
        self.last = now
        self.last_log = float("-inf")


class RateLimiter:
    """In-memory token-bucket limiter. Single event loop: no locking needed."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 50_000) -> None:
        if max_keys < 1:
            raise ValueError("max_keys must be >= 1")
        self._clock = clock
        self._max_keys = max_keys
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()

    def __len__(self) -> int:
        return len(self._buckets)

    def hit(self, key: str, limit_per_min: int) -> Decision:
        """Consume one token from ``key``'s bucket (capacity = ``limit_per_min``)."""
        if limit_per_min < 1:
            raise ValueError("limit_per_min must be >= 1")
        now = self._clock()
        rate = limit_per_min / 60.0
        b = self._buckets.get(key)
        if b is None:
            self._make_room(now)
            b = _Bucket(float(limit_per_min), now)
            self._buckets[key] = b
        else:
            b.tokens = min(float(limit_per_min), b.tokens + max(0.0, now - b.last) * rate)
            b.last = now
            self._buckets.move_to_end(key)
        if b.tokens >= 1.0:
            b.tokens -= 1.0
            return Decision(True, limit_per_min, int(b.tokens), 0.0)
        retry = (1.0 - b.tokens) / rate
        log = now - b.last_log >= _LOG_INTERVAL_S
        if log:
            b.last_log = now
        return Decision(False, limit_per_min, 0, retry, should_log=log)

    def _make_room(self, now: float) -> None:
        if len(self._buckets) < self._max_keys:
            return
        # Buckets idle >= 60 s are full again: dropping them is lossless.
        stale = [k for k, b in self._buckets.items() if now - b.last >= 60.0]
        for k in stale:
            del self._buckets[k]
        # Still full (a flood of distinct keys): evict least-recently-used 10%.
        if len(self._buckets) >= self._max_keys:
            for _ in range(max(1, self._max_keys // 10)):
                self._buckets.popitem(last=False)
