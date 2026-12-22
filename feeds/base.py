"""Feed base utilities shared by all sources."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger(__name__)

# Price source priority — identical to the Node engine. Higher wins.
SOURCE_RANK: dict[str, int] = {
    "mt5_ea": 100,
    "tradingview": 92,
    "deriv": 70,
    "finnhub": 60,
    "kraken": 57,
    "twelvedata": 52,
    "binance": 58,
    "exchangerate": 48,
    "stockdata": 45,
    "aletheia": 44,
    "candle": 40,
    "fred": 30,
    "treasury": 20,
    "yahoo": 42,
    "biquote": 46,
    "frankfurter": 43,
}

TF_MS: dict[str, int] = {
    "M1": 60_000, "M5": 300_000, "M15": 900_000, "M30": 1_800_000,
    "H1": 3_600_000, "H2": 7_200_000, "H4": 14_400_000, "H6": 21_600_000,
    "H8": 28_800_000, "H12": 43_200_000, "D1": 86_400_000, "W1": 604_800_000,
}

TF_SECONDS: dict[str, int] = {k: v // 1000 for k, v in TF_MS.items()}


BLOCKED_MARKERS = ("HTTP 451", "HTTP 530", "HTTP 403")


def looks_blocked(exc: BaseException | str) -> bool:
    """True when a connection error says the provider refuses this host rather than failing briefly."""
    text = str(exc)
    return any(m in text for m in BLOCKED_MARKERS)


def build_headers(ua: str) -> dict[str, str]:
    return {"User-Agent": ua}


@dataclass
class FeedStats:
    name: str
    symbols: list[str] = field(default_factory=list)
    last_ok_ms: float = 0.0
    poll_ms: int = 60_000
    connected: bool = False
    enabled: bool = True
    errors: int = 0

    def mark_ok(self) -> None:
        self.last_ok_ms = time.time() * 1000
        self.connected = True
        self.blocked = False
        self.blocked_count = 0

    blocked: bool = False
    blocked_count: int = 0

    def mark_blocked(self, exc: Exception | str) -> float:
        """The provider refuses this host (HTTP 451/530/403). Retrying every few seconds cannot help,
        so say so once and return a long retry delay: 15 min, then 30 min, then hourly."""
        self.connected = False
        self.errors += 1
        self.blocked_count += 1
        if not self.blocked:
            self.blocked = True
            log.warning("feed blocked: %s refuses this host (%s); retrying quietly every 15-60 min. "
                        "Other sources cover its symbols.", self.name, exc)
        return float(min(900 * 2 ** (self.blocked_count - 1), 3600))

    def mark_error(self, exc: Exception | str | None = None) -> None:
        self.connected = False
        self.errors += 1
        if exc is not None:
            log.warning("feed error: %s — %s", self.name, exc)

    def is_connected(self) -> bool:
        if not self.enabled:
            return False
        if self.poll_ms <= 0:
            return self.connected
        return (time.time() * 1000 - self.last_ok_ms) < 3 * self.poll_ms

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "connected": self.is_connected(),
            "symbols": self.symbols,
            "lastOkMs": round(self.last_ok_ms),
            "pollMs": self.poll_ms,
            "errors": self.errors,
            "enabled": self.enabled,
            "blocked": self.blocked,
        }


async def fetch_json(url: str, *, timeout: float = 15.0, headers: dict[str, str] | None = None,
                     method: str = "GET", json_body: Any = None) -> Any:
    """GET/POST JSON with a hard timeout. Raises on HTTP >= 400."""
    async with httpx.AsyncClient(timeout=timeout, headers=headers or {}) as client:
        if method == "POST":
            r = await client.post(url, json=json_body)
        else:
            r = await client.get(url)
        if r.status_code >= 400:
            # Never log the query string (API keys travel there) or a raw HTML page.
            body = " ".join(r.text[:200].split())
            if body.lstrip().lower().startswith(("<!doctype", "<html")):
                body = "HTML error page (likely blocked or rate-limited)"
            raise RuntimeError(f"HTTP {r.status_code} from {url.split('?')[0]}: {body[:120]}")
        return r.json()


def to_ms(ts: Any) -> int | None:
    """Normalize a timestamp to ms epoch. Values < 1e12 are treated as seconds."""
    if ts is None:
        return None
    try:
        v = float(ts)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return int(v * 1000) if v < 1e12 else int(v)


class Backoff:
    """Exponential reconnect delay with jitter.

    Jitter matters: after a provider blip every client reconnects at once, and
    a fixed delay turns that into a synchronised stampede (or, for a banned or
    geo-blocked address, a hammering loop). ``reset()`` is called on proof of
    life (a valid tick), not merely on a successful connect, so a server that
    accepts and immediately drops us keeps backing off.
    """

    def __init__(self, initial: float = 1.0, factor: float = 1.6, cap: float = 60.0,
                 jitter: float = 0.2, rng: Callable[[], float] = random.random) -> None:
        if initial <= 0 or factor < 1 or cap < initial or not 0 <= jitter < 1:
            raise ValueError("invalid backoff parameters")
        self._initial, self._factor, self._cap, self._jitter = initial, factor, cap, jitter
        self._rng = rng
        self._current = initial

    def next(self) -> float:
        base = self._current
        self._current = min(self._cap, self._current * self._factor)
        return base * (1 + self._jitter * (2 * self._rng() - 1))

    def reset(self) -> None:
        self._current = self._initial


async def supervise(name: str, run: Callable[[], Awaitable[None]], stats: FeedStats | None = None,
                    backoff: Backoff | None = None,
                    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    """Keep a feed alive. A feed task that dies from an unexpected exception
    would otherwise stay dead silently (the manager only logs at shutdown), so
    its symbols would just go stale. Cancellation propagates; a clean return
    (a disabled feed) ends supervision without a restart.
    """
    backoff = backoff or Backoff(initial=2.0, cap=60.0)
    while True:
        try:
            await run()
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            delay = backoff.next()
            log.exception("feed %s crashed; restarting in %.1fs", name, delay)
            if stats is not None:
                stats.mark_error(exc)
            await sleep(delay)
