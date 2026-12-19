"""Which emitted signal is still live, so one setup is announced once.

The engine re-analyses every cycle. Without memory, a setup that keeps passing
every gate would be emitted (saved, pushed) again each time. The signal's own
levels already say when it is over, so no fixed cooldown is needed:

A signal stays **active** until the first of
  * price reaches its stop (invalidated) or its take-profit (played out),
  * an outcome is recorded for it,
  * an opposite-direction signal supersedes it, or
  * ``max_age_ms`` passes -- a backstop so a market that never reaches either
    level cannot silence the symbol forever.

While active, a repeat in the same direction is a repeat, not a new signal.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

__all__ = ["ActiveSignal", "Settlement", "SignalLifecycle", "active_from_doc"]

_DIRECTION = {"LONG": "LONG", "BUY": "LONG", "SHORT": "SHORT", "SELL": "SHORT"}


@dataclass(frozen=True, slots=True)
class ActiveSignal:
    signal_id: str
    symbol: str
    direction: str            # "LONG" | "SHORT"
    stop: float
    target: float | None
    emitted_ms: int
    risk_pct: float | None = None  # % of balance the signal risked; None if unknown (older signals)
    entry: float | None = None     # the signal's entry; None when unknown (older signals)


@dataclass(frozen=True, slots=True)
class Settlement:
    """A live signal whose own stop or target was reached, and what that was worth.

    ``r`` is the result in units of the signal's risk: a stop is exactly -1R, a
    target is the signal's reward-to-risk. ``None`` when the entry was not
    recorded, because the reward cannot then be worked out and must not be guessed.
    Fills, spread and slippage are not modelled: this is the signal's levels, not a
    broker statement.
    """

    signal: ActiveSignal
    outcome: str              # "WIN" | "LOSS"
    r: float | None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if value == value and abs(value) != float("inf") else None


def active_from_doc(doc: dict[str, Any]) -> ActiveSignal | None:
    """Rebuild an ``ActiveSignal`` from a stored signal document.

    Returns ``None`` when the document lacks what is needed to know when the
    signal ends (id, symbol, direction, a numeric stop, a timestamp): a signal we
    cannot track is never treated as live, so it cannot suppress a new one.
    """
    direction = _DIRECTION.get(str(doc.get("action", "")).upper())
    stop = _number((doc.get("stopLoss") or {}).get("price"))
    emitted = _number(doc.get("timestamp"))
    signal_id, symbol = doc.get("id"), doc.get("symbol")
    if not (direction and stop is not None and emitted is not None
            and isinstance(signal_id, str) and signal_id and isinstance(symbol, str) and symbol):
        return None
    targets = doc.get("targets") or []
    target = _number(targets[0].get("price")) if targets and isinstance(targets[0], dict) else None
    risk = _number(doc.get("riskPct"))
    entry = _number((doc.get("entry") or {}).get("midPoint"))
    return ActiveSignal(signal_id, symbol, direction, stop, target, int(emitted),
                        risk if risk is not None and risk > 0 else None,
                        entry if entry is not None and entry > 0 else None)


class SignalLifecycle:
    def __init__(self, max_age_ms: int) -> None:
        if max_age_ms <= 0:
            raise ValueError("max_age_ms must be positive")
        self.max_age_ms = max_age_ms
        self._active: dict[str, ActiveSignal] = {}

    def active(self, symbol: str) -> ActiveSignal | None:
        return self._active.get(symbol)

    def register(self, signal: ActiveSignal) -> None:
        """A newly emitted signal becomes the symbol's live one (superseding any other).

        The direction is normalised to LONG/SHORT; an unknown one raises rather than
        letting the stop/target logic quietly apply the wrong side."""
        direction = _DIRECTION.get(signal.direction.upper())
        if direction is None:
            raise ValueError(f"unknown signal direction {signal.direction!r}")
        self._active[signal.symbol] = replace(signal, direction=direction)

    def seed(self, signals: Iterable[ActiveSignal]) -> None:
        """Restore live signals after a restart. The newest per symbol wins, and a
        signal registered since is never replaced by an older stored one."""
        for sig in signals:
            current = self._active.get(sig.symbol)
            if current is None or sig.emitted_ms > current.emitted_ms:
                self._active[sig.symbol] = sig

    def settle(self, symbol: str, *, now_ms: int, price: float,
               bars: Iterable[tuple[int, float, float]],
               recorded_ids: set[str]) -> Settlement | None:
        """If the symbol's live signal has reached its stop or target, remove it and say which.

        Only a level being reached settles a signal. Expiry, a recorded outcome or
        being superseded are not trade results, so they return ``None`` and leave the
        normal ``live_signal`` rules to drop the signal. When the stop and the target
        both fall inside the bars seen since emission the order is unknowable from
        highs and lows, so it is scored as the loss.
        """
        live = self._active.get(symbol)
        if live is None or live.signal_id in recorded_ids or now_ms - live.emitted_ms > self.max_age_ms:
            return None
        high = low = price
        for opened, bar_high, bar_low in bars:
            if opened > live.emitted_ms:
                high, low = max(high, bar_high), min(low, bar_low)
        if live.direction == "LONG":
            hit_stop, hit_target = low <= live.stop, live.target is not None and high >= live.target
        else:
            hit_stop, hit_target = high >= live.stop, live.target is not None and low <= live.target
        if not (hit_stop or hit_target):
            return None
        del self._active[symbol]
        if hit_stop:
            return Settlement(live, "LOSS", -1.0)
        r = None
        if live.entry is not None and live.target is not None and live.entry != live.stop:
            r = round(abs(live.target - live.entry) / abs(live.entry - live.stop), 3)
        return Settlement(live, "WIN", r)

    def live_signal(self, symbol: str, *, now_ms: int, price: float,
                    bars: Iterable[tuple[int, float, float]],
                    recorded_ids: set[str]) -> ActiveSignal | None:
        """The symbol's live signal after dropping it if it has ended.

        ``bars`` are ``(open_time_ms, high, low)``; only bars opened after the
        signal was emitted count, because earlier extremes happened before it
        existed. ``price`` is the latest price (covers the bar of emission).
        """
        live = self._active.get(symbol)
        if live is not None and self._ended(live, now_ms, price, bars, recorded_ids):
            del self._active[symbol]
            return None
        return live

    def repeat_of(self, symbol: str, direction: str, *, now_ms: int, price: float,
                  bars: Iterable[tuple[int, float, float]],
                  recorded_ids: set[str]) -> ActiveSignal | None:
        """The live signal a new ``direction`` signal would repeat, or ``None`` if it is new."""
        live = self.live_signal(symbol, now_ms=now_ms, price=price, bars=bars,
                                recorded_ids=recorded_ids)
        return live if live is not None and live.direction == _DIRECTION.get(direction.upper()) else None

    def open_signals(self, *, excluding: str) -> list[ActiveSignal]:
        """Live signals on every symbol except ``excluding``: the exposure already out there."""
        return [s for sym, s in self._active.items() if sym != excluding]

    def _ended(self, sig: ActiveSignal, now_ms: int, price: float,
               bars: Iterable[tuple[int, float, float]], recorded_ids: set[str]) -> bool:
        if sig.signal_id in recorded_ids or now_ms - sig.emitted_ms > self.max_age_ms:
            return True
        high = low = price
        for opened, bar_high, bar_low in bars:
            if opened > sig.emitted_ms:
                high, low = max(high, bar_high), min(low, bar_low)
        if sig.direction == "LONG":
            return low <= sig.stop or (sig.target is not None and high >= sig.target)
        return high >= sig.stop or (sig.target is not None and low <= sig.target)
