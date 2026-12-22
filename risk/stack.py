"""Risk stack: correlation gates, drawdown circuit breaker, session filter,
position sizer. Ports of Node `risk-engine/` modules — thresholds verbatim.

Risk gates are deterministic and final. No agent, model or advisor overrides
them.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Iterable
from datetime import date
from typing import Any, ClassVar

import numpy as np

log = logging.getLogger(__name__)

MIN_RISK_PCT = 0.25  # per-trade risk floor (percent of balance)

KNOWN_CORRELATIONS = {
    ("EURUSD", "GBPUSD"): 0.85, ("EURUSD", "USDCHF"): -0.90, ("BTCUSDT", "ETHUSDT"): 0.90,
    ("EURUSD", "UUP"): -0.97,
}
CORRELATION_GROUPS = [
    {"USD_MAJORS": ["EURUSD", "GBPUSD", "AUDUSD", "NZDUSD"]},
    {"USD_JPY_GROUP": ["USDJPY", "USDCHF"]},
    {"GOLD_SILVER": ["XAUUSD", "XAGUSD"]},
    {"CRYPTO_MAJOR": ["BTCUSDT", "ETHUSDT"]},
    {"OIL_ENERGY": ["USOIL"]},
]
MAX_CLASS_EXPOSURE_PCT = {"FOREX_MAJOR": 6, "FOREX_CROSS": 4, "METALS": 4,
                          "CRYPTO": 5, "INDICES": 4, "ENERGY": 2}


def asset_class(symbol: str) -> str:
    s = symbol.upper()
    if s.endswith(("USDT", "USDC")):  # a crypto quote currency, not a substring: USDCHF / USDTRY are forex
        return "CRYPTO"
    if s.startswith(("XAU", "XAG")):
        return "METALS"
    if "OIL" in s or "CL=" in s or "USO" in s:
        return "ENERGY"
    if len(s) == 6 and s.endswith("USD") and not s.startswith("USD"):
        return "FOREX_MAJOR"
    if len(s) == 6 and "USD" in s:
        return "FOREX_CROSS"
    return "INDICES"


class CorrelationFilter:
    """Is there room for another signal alongside the ones already out there?

    Stateless: the caller passes the open signals, so there is a single source of
    truth for what is open (the signal lifecycle) and nothing here can drift from
    it. Correlation is the fixed table below (``KNOWN_CORRELATIONS``, then
    ``CORRELATION_GROUPS``): deterministic and auditable. A rolling correlation
    from price bars would need bars aligned by timestamp across markets with
    different hours; matching them by count instead would invent conflicts.
    """

    def __init__(self, max_open: int = 5, max_correlated: int = 2, threshold: float = 0.70) -> None:
        self.max_open = max_open
        self.max_correlated = max_correlated
        self.threshold = threshold

    @staticmethod
    def correlation(a: str, b: str) -> float:
        a, b = a.upper(), b.upper()
        for pair, value in KNOWN_CORRELATIONS.items():
            if set(pair) == {a, b}:
                return value
        for group in CORRELATION_GROUPS:
            names = next(iter(group.values()))
            if a in names and b in names:
                return 0.75
        return 0.0

    def check(self, symbol: str, direction: str, risk_pct: float,
              open_positions: Iterable[tuple[str, str, float]]) -> dict[str, Any]:
        """``open_positions`` are ``(symbol, direction, risk_pct)`` for signals on
        *other* symbols; the same symbol's own signal is the lifecycle's concern."""
        sym = symbol.upper()
        positions = [(s.upper(), d, r) for s, d, r in open_positions]
        if len(positions) >= self.max_open:
            return {"allowed": False, "reason": f"max open signals ({self.max_open})", "conflicts": []}
        compounding = 0
        conflicts: list[dict[str, Any]] = []
        for other, other_direction, _risk in positions:
            corr = self.correlation(sym, other)
            if abs(corr) >= self.threshold:
                # Positive correlation compounds when both point the same way,
                # negative when they point opposite ways.
                same_exposure = (other_direction == direction) if corr > 0 else (other_direction != direction)
                if same_exposure:
                    compounding += 1
                    conflicts.append({"symbol": other, "corr": round(corr, 3), "type": "COMPOUNDING"})
        if compounding >= self.max_correlated:
            return {"allowed": False, "reason": f"{compounding} compounding correlated signals",
                    "conflicts": conflicts}
        new_class = asset_class(sym)
        class_risk = sum(r for s, _d, r in positions if asset_class(s) == new_class)
        cap = MAX_CLASS_EXPOSURE_PCT[new_class]
        if class_risk + risk_pct > cap:
            return {"allowed": False, "reason": f"{new_class} exposure {class_risk + risk_pct:.1f}% > {cap}%",
                    "conflicts": conflicts}
        return {"allowed": True, "reason": None, "conflicts": conflicts}


class DrawdownGuard:
    """Circuit breaker + adaptive sizing factor."""

    def __init__(self, max_daily_loss_pct: float = 3.0, max_drawdown_pct: float = 10.0,
                 max_consec_loss: int = 4, max_trades_per_day: int = 10,
                 weekly_loss_limit_pct: float = 7.0) -> None:
        self.max_daily = max_daily_loss_pct
        self.max_dd = max_drawdown_pct
        self.max_consec = max_consec_loss
        self.max_trades = max_trades_per_day
        self.weekly_limit = weekly_loss_limit_pct
        self.daily_pnl = 0.0
        self.weekly_pnl = 0.0
        self.trades_today = 0
        self.consec_loss = 0
        self.peak_balance = 0.0
        self.balance = 0.0
        self.state = "CLOSED"
        self._year, self._day, self._week = self._clock()

    def set_balance(self, balance: float) -> None:
        self.balance = balance
        self.peak_balance = max(self.peak_balance, balance)

    def record(self, pnl_pct: float, won: bool | None) -> None:
        """Record a closed trade. `won=None` (break-even) counts as a trade but
        leaves the loss streak untouched."""
        self._roll_day()
        self.daily_pnl += pnl_pct
        self.weekly_pnl += pnl_pct
        self.trades_today += 1
        if won is True:
            self.consec_loss = 0
        elif won is False:
            self.consec_loss += 1
        self._update_state()

    def to_dict(self) -> dict[str, Any]:
        return {"dailyPnl": self.daily_pnl, "weeklyPnl": self.weekly_pnl,
                "tradesToday": self.trades_today, "consecLoss": self.consec_loss,
                "peakBalance": self.peak_balance, "balance": self.balance,
                "day": self._day, "year": self._year, "week": list(self._week)}

    def load_dict(self, d: dict[str, Any]) -> None:
        """Restore state saved by `to_dict` (survives service restarts)."""
        self.daily_pnl = float(d.get("dailyPnl", 0.0))
        self.weekly_pnl = float(d.get("weeklyPnl", 0.0))
        self.trades_today = int(d.get("tradesToday", 0))
        self.consec_loss = int(d.get("consecLoss", 0))
        self.peak_balance = float(d.get("peakBalance", 0.0))
        self.balance = float(d.get("balance", 0.0))
        self._day = int(d.get("day", self._day))
        self._year = int(d.get("year", self._year))
        saved_week = d.get("week")
        if saved_week is None:
            # State written before weekly windows existed: its weeklyPnl was a
            # running total since the first trade, not a week's figure. Using it
            # would trip the weekly limit on old results, so drop it.
            if self.weekly_pnl:
                log.warning("risk state has no week marker; discarding legacy weeklyPnl=%.3f",
                            self.weekly_pnl)
            self.weekly_pnl = 0.0
        else:
            self._week = (int(saved_week[0]), int(saved_week[1]))
        self._roll_day()
        self._update_state()

    @staticmethod
    def _clock() -> tuple[int, int, tuple[int, int]]:
        """(UTC year, day-of-year, ISO (year, week)) -- the day and week buckets."""
        now = time.gmtime()
        iso = date(now.tm_year, now.tm_mon, now.tm_mday).isocalendar()
        return now.tm_year, now.tm_yday, (iso.year, iso.week)

    def _roll_day(self) -> None:
        """Open a new daily / weekly window when the UTC date or ISO week changes."""
        year, day, week = self._clock()
        if week != self._week:
            self._week = week
            self.weekly_pnl = 0.0
        if (year, day) != (self._year, self._day):
            self._year, self._day = year, day
            self.daily_pnl = 0.0
            self.trades_today = 0
            self.consec_loss = 0
            if self.state in ("WARNING", "HALF"):
                self.state = "CLOSED"

    def _update_state(self) -> None:
        dd = self.drawdown_pct()
        if (self.daily_pnl <= -self.max_daily or dd >= self.max_dd
                or self.consec_loss >= self.max_consec or self.weekly_pnl <= -self.weekly_limit):
            self.state = "OPEN"
        elif self.daily_pnl <= -0.67 * self.max_daily or dd >= 0.75 * self.max_dd or self.consec_loss >= 3:
            self.state = "HALF"
        elif self.daily_pnl <= -0.5 * self.max_daily or dd >= 0.5 * self.max_dd or self.consec_loss >= 2:
            self.state = "WARNING"
        else:
            self.state = "CLOSED"

    def drawdown_pct(self) -> float:
        if self.peak_balance <= 0 or self.balance <= 0:
            return 0.0
        return (self.peak_balance - self.balance) / self.peak_balance * 100

    def evaluate(self) -> dict[str, Any]:
        self._roll_day()
        self._update_state()
        factor = {"CLOSED": 1.0, "WARNING": 0.75, "HALF": 0.5, "OPEN": 0.0}.get(self.state, 1.0)
        if self.state == "OPEN":
            return {"allowed": False, "sizingFactor": 0.0, "reason": "circuit breaker OPEN",
                    "state": self.state, "warnings": []}
        if self.trades_today >= self.max_trades:
            return {"allowed": False, "sizingFactor": 0.0, "reason": "daily trade cap",
                    "state": self.state, "warnings": []}
        warnings = []
        if self.state == "HALF":
            warnings.append("circuit breaker HALF — sizing halved")
        elif self.state == "WARNING":
            warnings.append("circuit breaker WARNING — sizing reduced")
        return {"allowed": True, "sizingFactor": factor, "reason": None,
                "state": self.state, "warnings": warnings,
                "dailyPnl": round(self.daily_pnl, 3), "weeklyPnl": round(self.weekly_pnl, 3),
                "consecLoss": self.consec_loss, "dailyTrades": self.trades_today,
                "drawdownPct": round(self.drawdown_pct(), 3)}


class SessionFilter:
    """Session/news/weekend gate — returns a size multiplier (0 = block)."""

    LIQUIDITY: ClassVar[dict[str, list[float]]] = {
        "FOREX_MAJOR": [0.3, 0.2, 0.2, 0.2, 0.3, 0.5, 0.7, 0.9, 1.0, 0.95, 0.9, 0.85, 0.8, 0.9, 1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.35, 0.35, 0.3],
        "CRYPTO": [0.8] * 24,
        "METALS": [0.3, 0.2, 0.2, 0.2, 0.3, 0.5, 0.7, 0.9, 1.0, 0.95, 0.9, 0.85, 0.8, 0.9, 1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.35, 0.35, 0.3],
        "INDICES": [0.2] * 7 + [0.5, 0.9, 1.0, 1.0, 1.0, 0.9, 0.7, 0.4] + [0.2] * 9,
        "ENERGY": [0.2] * 7 + [0.5, 0.9, 1.0, 1.0, 1.0, 0.9, 0.7, 0.4] + [0.2] * 9,
        "FOREX_CROSS": [0.3, 0.2, 0.2, 0.2, 0.3, 0.5, 0.7, 0.9, 1.0, 0.95, 0.9, 0.85, 0.8, 0.9, 1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.35, 0.35, 0.3],
    }

    def __init__(self, require_killzone: bool = False) -> None:
        self.require_killzone = require_killzone

    def check(self, symbol: str, ts_ms: int | None = None,
              news_events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        ts = time.gmtime((ts_ms or time.time() * 1000) / 1000)
        sym = symbol.upper()
        klass = asset_class(sym)
        is_crypto = klass == "CRYPTO"
        hour = ts.tm_hour + ts.tm_min / 60
        breakdown: dict[str, Any] = {"assetClass": klass, "utcHour": ts.tm_hour}
        # weekend
        if not is_crypto and (ts.tm_wday == 5 or (ts.tm_wday == 6 and hour < 21) or (ts.tm_wday == 4 and hour >= 21)):
            return {"allowed": False, "reason": "weekend", "multiplier": 0.0, "assetClass": klass,
                    "breakdown": breakdown}
        # liquidity
        curve = self.LIQUIDITY.get(klass, self.LIQUIDITY["FOREX_MAJOR"])
        liq = curve[min(ts.tm_hour, len(curve) - 1)] * 100  # a short curve must never crash analysis
        breakdown["liquidity"] = round(liq, 1)
        if liq < 15:
            return {"allowed": False, "reason": "illiquid hour", "multiplier": 0.0,
                    "assetClass": klass, "breakdown": breakdown}
        # news blackout
        multiplier = liq / 100
        is_pre_event = False
        for ev in news_events or []:
            mins = (float(ev.get("time", 0)) - (ts_ms or time.time() * 1000)) / 60_000
            tier = str(ev.get("tierHint") or "")
            pre, post = {"TIER_1": (60, 30), "TIER_2": (30, 20)}.get(tier, (15, 10))
            if -post <= mins <= pre:
                if mins <= 15 and tier in ("TIER_1", "TIER_2"):
                    return {"allowed": False, "reason": f"news blackout: {ev.get('name')}",
                            "multiplier": 0.0, "assetClass": klass, "breakdown": breakdown}
                if 0 < mins <= pre:
                    is_pre_event = True
                    multiplier *= 0.5 if tier == "TIER_1" else 0.75
                    breakdown["calendar"] = f"pre-event {ev.get('name')}"
        if self.require_killzone and not is_crypto and not (13 <= ts.tm_hour < 16):
            return {"allowed": False, "reason": "killzone required", "multiplier": 0.0,
                    "assetClass": klass, "breakdown": breakdown}
        return {"allowed": True, "reason": None, "multiplier": round(float(np.clip(multiplier, 0.30, 1.20)), 3),
                "assetClass": klass, "isPreEvent": is_pre_event,
                "liquidityTier": "PRIME" if liq >= 85 else "GOOD" if liq >= 60 else "FAIR" if liq >= 35 else "POOR",
                "breakdown": breakdown}


class PositionSizer:
    """ATR-based sizing with volatility scaling, drawdown and session factors."""

    LOT_STEP: ClassVar[dict[str, float]] = {"BTCUSDT": 0.001, "ETHUSDT": 0.01, "XAUUSD": 0.01, "EURUSD": 0.01, "GBPUSD": 0.01}

    def __init__(self, balance: float, risk_pct: float, max_risk_pct: float = 2.0,
                 leverage: int = 20, drawdown: DrawdownGuard | None = None) -> None:
        self.balance = balance
        self.risk_pct = risk_pct
        self.max_risk_pct = max_risk_pct
        self.leverage = leverage
        self.drawdown = drawdown

    def size(self, symbol: str, entry: float, stop_loss: float,
             session_mult: float = 1.0, atr: float | None = None) -> dict[str, Any]:
        if entry <= 0 or stop_loss <= 0 or entry == stop_loss:
            return {"approved": False, "reason": "invalid entry/stop geometry", "positionSize": 0}
        if self.balance <= 0:
            return {"approved": False, "reason": "account balance unknown — set ACCOUNT_BALANCE or sync the EA",
                    "positionSize": 0}
        risk_pct = self.risk_pct
        if atr and entry:
            atr_pct = atr / entry
            if atr_pct > 0.015:
                risk_pct *= 0.5
            elif atr_pct < 0.003:
                risk_pct *= 1.5
        risk_pct = min(risk_pct * session_mult, self.max_risk_pct)
        # Floor against micro-sizing in thin sessions, but never above the risk
        # the operator configured: a 0.1% setting must not be lifted to 0.25%.
        risk_pct = max(risk_pct, min(MIN_RISK_PCT, self.risk_pct))
        dd_eval = self.drawdown.evaluate() if self.drawdown else {"allowed": True, "sizingFactor": 1.0}
        if not dd_eval.get("allowed"):
            return {"approved": False, "reason": dd_eval.get("reason"), "positionSize": 0,
                    "drawdown": dd_eval}
        risk_pct *= dd_eval.get("sizingFactor", 1.0)
        risk_amount = self.balance * risk_pct / 100
        sl_distance = abs(entry - stop_loss)
        step = self.LOT_STEP.get(symbol.upper(), 0.01)
        # Round DOWN to the lot step so the filled risk can never exceed the
        # budget; the epsilon absorbs float error (0.3 / 0.1 == 2.9999999999999996).
        units = round(math.floor(risk_amount / sl_distance / step + 1e-9) * step, 8)
        if units <= 0:
            return {"approved": False, "positionSize": 0,
                    "reason": f"risk budget {risk_amount:.2f} is below the minimum lot ({step}) "
                              f"at a stop distance of {sl_distance:.6g}"}
        position_value = units * entry
        margin = position_value / self.leverage
        if margin > 0.9 * self.balance:
            return {"approved": False, "reason": "insufficient margin", "positionSize": 0}
        return {"approved": True, "reason": None, "positionSize": units,
                "sizing": {"units": units, "positionValue": round(position_value, 2),
                           "riskAmount": round(risk_amount, 2), "effectiveRiskPct": round(risk_pct, 3),
                           "margin": round(margin, 2), "slDistance": round(sl_distance, 6),
                           "lotStep": step, "sessionMultiplier": session_mult,
                           "drawdownFactor": dd_eval.get("sizingFactor", 1.0)}}
