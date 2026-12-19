"""Trade simulation and honest statistics. Pure functions, no I/O."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

__all__ = ["Trade", "bootstrap_ci", "metrics", "simulate_trade", "verdict_text"]

MIN_TRADES_FOR_A_VERDICT = 30


@dataclass(frozen=True, slots=True)
class Trade:
    opened_ms: int
    direction: str            # "LONG" | "SHORT"
    fill: float               # entry price after costs
    stop: float
    target: float
    exit_price: float         # after costs
    exit_reason: str          # "stop" | "target" | "timeout"
    bars_held: int
    r: float                  # result in units of the risk taken, net of costs
    strength: float           # abs(raw consensus score) when the signal fired

    def as_dict(self) -> dict:
        return asdict(self)


def simulate_trade(direction: str, bars: list[dict], *, fill_open: float, stop: float, target: float,
                   cost_frac: float, max_hold: int) -> tuple[float, str, float, int] | None:
    """Fill at ``fill_open`` (the next bar's open, so the signal is acted on only after it
    existed), then walk forward bar by bar.

    ``cost_frac`` is the round trip cost as a fraction of price (spread plus slippage); half
    is paid on the way in and half on the way out, always against the trader. If a bar
    reaches both stop and target the stop is assumed first: highs and lows cannot say which
    came first, and flattering the result is not an option.

    Returns ``(fill, reason, exit_price, bars_held)`` or ``None`` when the trade is not
    takeable (the open is already beyond the stop or the target, or there is no bar to fill on).
    """
    if not bars or direction not in ("LONG", "SHORT"):
        return None
    half = cost_frac / 2.0
    long = direction == "LONG"
    fill = fill_open * (1 + half) if long else fill_open * (1 - half)
    if (long and not stop < fill < target) or (not long and not target < fill < stop):
        return None
    for held, bar in enumerate(bars[:max_hold], start=1):
        hit_stop = bar["low"] <= stop if long else bar["high"] >= stop
        hit_target = bar["high"] >= target if long else bar["low"] <= target
        if hit_stop:
            return fill, "stop", stop * (1 - half) if long else stop * (1 + half), held
        if hit_target:
            return fill, "target", target * (1 - half) if long else target * (1 + half), held
    last = bars[min(max_hold, len(bars)) - 1]
    close = last["close"]
    return fill, "timeout", close * (1 - half) if long else close * (1 + half), min(max_hold, len(bars))


def r_multiple(direction: str, fill: float, stop: float, exit_price: float) -> float:
    risk = abs(fill - stop)
    move = exit_price - fill if direction == "LONG" else fill - exit_price
    return move / risk


def bootstrap_ci(rs: list[float], *, n: int = 4000, seed: int = 7) -> tuple[float, float] | None:
    """95% range for the true average R, by resampling the trades. ``None`` with < 2 trades."""
    if len(rs) < 2:
        return None
    arr = np.asarray(rs, dtype=float)
    rng = np.random.default_rng(seed)
    means = arr[rng.integers(0, len(arr), size=(n, len(arr)))].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(lo), float(hi)


def metrics(trades: list[Trade]) -> dict:
    """Net-of-cost statistics in R. Everything is ``None`` rather than 0 when it cannot be known."""
    rs = [t.r for t in trades]
    n = len(rs)
    if n == 0:
        return {"trades": 0, "winRate": None, "avgR": None, "totalR": None, "profitFactor": None,
                "maxDrawdownR": None, "longestLosingStreak": None, "avgR95": None}
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]
    equity = np.cumsum(rs)
    peak = np.maximum.accumulate(np.concatenate([[0.0], equity]))[1:]
    streak = longest = 0
    for r in rs:
        streak = streak + 1 if r < 0 else 0
        longest = max(longest, streak)
    gross_loss = -sum(losses)
    ci = bootstrap_ci(rs)
    return {
        "trades": n,
        "winRate": round(len(wins) / n, 4),
        "avgR": round(float(np.mean(rs)), 4),
        "totalR": round(float(sum(rs)), 3),
        "profitFactor": round(sum(wins) / gross_loss, 3) if gross_loss > 0 else None,
        "maxDrawdownR": round(float((peak - equity).max()), 3),
        "longestLosingStreak": longest,
        "avgR95": [round(ci[0], 4), round(ci[1], 4)] if ci else None,
    }


def verdict_text(m: dict) -> str:
    """One plain sentence on what a result does and does not show."""
    n = m["trades"]
    if n < MIN_TRADES_FOR_A_VERDICT:
        return f"NOT PROVEN: only {n} trades; at least {MIN_TRADES_FOR_A_VERDICT} are needed before the average means anything."
    lo, hi = m["avgR95"]
    if lo > 0:
        return (f"EDGE SHOWN IN THIS DATA: average {m['avgR']:+.3f}R per trade after costs, and the 95% range "
                f"({lo:+.3f}R to {hi:+.3f}R) stays above zero. Still only past data; confirm out of sample and live.")
    if hi < 0:
        return (f"LOSES MONEY: average {m['avgR']:+.3f}R per trade after costs, and the 95% range "
                f"({lo:+.3f}R to {hi:+.3f}R) stays below zero.")
    return (f"NOT PROVEN: average {m['avgR']:+.3f}R per trade, but the 95% range ({lo:+.3f}R to {hi:+.3f}R) "
            f"includes zero, so this could be luck either way.")


def finite(x: float) -> bool:
    return isinstance(x, int | float) and math.isfinite(x)
