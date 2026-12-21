"""Assembles the Intel snapshot from the live candle store. Pure reads; cached for a few seconds."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from .analytics import (
    correlation_matrix,
    currency_strength,
    move_z,
    pct_change,
    risk_regime,
    sessions,
    volatility_regime,
)

CACHE_S = 8.0


class IntelService:
    name = "intel"

    def __init__(self, fm: Any, symbols: list[str]) -> None:
        self.fm = fm
        self.symbols = list(symbols)
        self._cache: tuple[float, dict[str, Any]] | None = None

    def snapshot(self, now: datetime | None = None, use_cache: bool = True) -> dict[str, Any]:
        mono = time.monotonic()
        if use_cache and now is None and self._cache and mono - self._cache[0] < CACHE_S:
            return self._cache[1]
        now = now or datetime.now(UTC)
        store = self.fm.store
        h1 = {s: store.get(s, "H1") for s in self.symbols}
        d1 = {s: store.get(s, "D1") for s in self.symbols}
        lp = getattr(store, "last_prices", {}) or {}

        chg24 = {s: pct_change(h1[s], 24) for s in self.symbols}
        chg5d: dict[str, float | None] = {}
        z5: dict[str, float | None] = {}
        for s in self.symbols:
            ret, z = move_z(d1[s], 5)
            if ret is None:                                 # no daily history yet: 5 days of hourly bars
                ret, z = move_z(h1[s], 120)
            chg5d[s], z5[s] = ret, z

        movers = []
        for s in self.symbols:
            if chg24[s] is None and chg5d[s] is None:
                continue
            px = (lp.get(s) or {}).get("price") or (h1[s][-1]["close"] if h1[s] else None)
            movers.append({"symbol": s, "price": px, "chg24h": None if chg24[s] is None else round(chg24[s], 3),
                           "chg5d": None if chg5d[s] is None else round(chg5d[s], 3),
                           "z5d": None if z5[s] is None else round(z5[s], 2)})
        movers.sort(key=lambda m: -(abs(m["chg24h"]) if m["chg24h"] is not None else 0.0))

        snap = {
            "ok": True, "asOf": int(now.timestamp() * 1000),
            "sessions": sessions(now),
            "strength": {"h24": currency_strength(chg24), "d5": currency_strength(chg5d)},
            "risk": risk_regime(z5),
            "movers": movers,
            "volatility": {s: v for s in self.symbols if (v := volatility_regime(h1[s])) is not None},
            "correlation": correlation_matrix(h1),
        }
        if now is None or use_cache:
            self._cache = (mono, snap)
        return snap
