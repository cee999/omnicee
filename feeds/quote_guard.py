"""Quote integrity: decide whether an incoming tick may become *the* price.

A tick that is accepted writes ``last_prices`` AND is folded into every candle
timeframe, where an outlier permanently stretches that bar's high/low and
distorts ATR-based stops. So bad ticks must be stopped *before* either write.

Three rules, applied in order (pure, no I/O, unit-tested):

1. STALE_TICK / FUTURE_TICK: the tick carries its own market timestamp and it is
   too old, or in the future. Closed markets and replayed quotes land here.
2. REFERENCE_FALLBACK: daily/hourly reference rates (ECB, exchangerate, ...) may
   only fill a gap. They must never overwrite a quote from a live source that
   is still fresh.
3. SOURCE_MISMATCH: when the price source *changes*, the new price must agree
   with the fresh price it replaces (per-asset tolerance). This catches a
   different instrument or a bad print arriving from a secondary source.
   Ticks from the same source as the current price are never second-guessed, so
   a genuine fast move is not suppressed.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum

FRESH_MS = 60_000                 # a quote this young is the reference for cross-source checks
REFERENCE_HOLD_MS = 120_000       # reference sources cannot displace a quote younger than this
MAX_TICK_AGE_MS = 5 * 60_000      # a tick whose own timestamp is older than this is not live
MAX_FUTURE_SKEW_MS = 10_000
_LOG_INTERVAL_MS = 60_000

# Slow-moving rates: fine to fill an empty slot, never allowed to overwrite a live one.
REFERENCE_SOURCES = frozenset({"exchangerate", "frankfurter", "stockdata", "fred", "treasury"})


class Reason(str, Enum):
    STALE_TICK = "stale_tick"
    FUTURE_TICK = "future_tick"
    REFERENCE_FALLBACK = "reference_fallback"
    SOURCE_MISMATCH = "source_mismatch"


@dataclass(frozen=True, slots=True)
class Verdict:
    accept: bool
    reason: Reason | None = None
    deviation_pct: float | None = None
    should_log: bool = False


ACCEPT = Verdict(True)


def tolerance_pct(symbol: str) -> float:
    """Max disagreement between two sources before a switch is rejected.

    Genuine cross-source spread is a few hundredths of a percent for FX and
    metals, so 0.5 % there is a wide margin; crypto and the oil/ETF symbols are
    noisier. A real move shows up in the incumbent source too, so a tight
    tolerance cannot lock the price: the incumbent keeps updating.
    """
    s = symbol.upper()
    if s.endswith("USDT"):
        return 1.5
    if len(s) == 6 and s.isalpha():
        return 0.5
    return 1.5


class QuoteGuard:
    def __init__(self, clock_ms: Callable[[], int] | None = None) -> None:
        self._clock = clock_ms or (lambda: int(time.time() * 1000))
        self.rejected: dict[tuple[str, str, str], int] = {}
        self._last_log: dict[tuple[str, str, str], int] = {}

    def check(self, symbol: str, price: float, source: str, ts_ms: int | None,
              prev: Mapping[str, object] | None, now_ms: int | None = None) -> Verdict:
        """May ``price`` from ``source`` replace ``prev`` (the current row, if any)?

        ``ts_ms`` is the tick's *own* market time when the source supplies one,
        else None (arrival time carries no evidence about market time).
        """
        now = now_ms if now_ms is not None else self._clock()

        if ts_ms is not None:
            if now - ts_ms > MAX_TICK_AGE_MS:
                return self._reject(symbol, source, Reason.STALE_TICK, None, now)
            if ts_ms - now > MAX_FUTURE_SKEW_MS:
                return self._reject(symbol, source, Reason.FUTURE_TICK, None, now)

        if not prev or prev.get("source") == source:
            return ACCEPT  # nothing to compare with, or same source: never second-guessed
        prev_price, prev_at = prev.get("price"), prev.get("atMs")
        if (isinstance(prev_price, bool) or not isinstance(prev_price, (int, float))
                or prev_price <= 0 or isinstance(prev_at, bool)
                or not isinstance(prev_at, (int, float))):
            return ACCEPT  # incumbent row is unusable: it cannot veto anything
        age = now - prev_at

        if source in REFERENCE_SOURCES and age <= REFERENCE_HOLD_MS:
            return self._reject(symbol, source, Reason.REFERENCE_FALLBACK, None, now)

        if age <= FRESH_MS:
            dev = abs(price - prev_price) / prev_price * 100.0
            if dev > tolerance_pct(symbol):
                return self._reject(symbol, source, Reason.SOURCE_MISMATCH, dev, now)
        return ACCEPT

    def total_rejected(self) -> int:
        return sum(self.rejected.values())

    def snapshot(self) -> dict[str, object]:
        by_reason: dict[str, int] = {}
        for (_, _, reason), n in self.rejected.items():
            by_reason[reason] = by_reason.get(reason, 0) + n
        return {"total": self.total_rejected(), "byReason": by_reason,
                "detail": [{"symbol": s, "source": src, "reason": r, "count": n}
                           for (s, src, r), n in sorted(self.rejected.items())]}

    def _reject(self, symbol: str, source: str, reason: Reason,
                dev: float | None, now: int) -> Verdict:
        key = (symbol, source, reason.value)
        self.rejected[key] = self.rejected.get(key, 0) + 1
        log = now - self._last_log.get(key, -_LOG_INTERVAL_MS) >= _LOG_INTERVAL_MS
        if log:
            self._last_log[key] = now
        return Verdict(False, reason, dev, should_log=log)
