"""Replay the analysis pipeline over historical bars and score the trades it would have taken.

    python -m backtest.run --csv XAUUSD_M15.csv --symbol XAUUSD --timeframe M15 --cost-bps 3

What is replayed: the pipeline (regime, agents, consensus, risk gates, stop/target placement)
plus the engine's score threshold. What is NOT replayed: the later engine layers (Monte Carlo,
Bayesian, ensemble veto, gold desk, session filter, news, COT). So this tests the core signal
logic, not the whole product, and live behaviour will be stricter. Higher timeframes only show
bars that had closed. Trades fill at the NEXT bar's open, with costs, and the stop wins a tie.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import sys
from typing import Any

from backtest.data import Bar, HigherTimeframe, load_csv
from backtest.sim import Trade, metrics, r_multiple, simulate_trade, verdict_text
from config import Settings
from contracts.market import Candle, MarketSnapshot, Series
from ensemble.calibration import Calibrator
from feeds.base import TF_MS
from orchestrator.engine import Orchestrator
from pipeline import PipelineDeps, analyse

HIGHER = ("M15", "H1", "H4", "D1")
WARMUP_BARS = 120


def _candle(b: Bar) -> Candle:
    return Candle(time=int(b["time"]), open=b["open"], high=b["high"], low=b["low"],
                  close=b["close"], volume=b["volume"])


async def run_backtest(bars: list[Bar], symbol: str, timeframe: str, *, cost_bps: float = 3.0,
                       min_score: float | None = None, step: int = 1, max_hold: int = 96,
                       split: float = 0.7, pip_size: float = 0.0001,
                       settings: Settings | None = None) -> dict[str, Any]:
    if timeframe not in TF_MS:
        raise ValueError(f"unknown timeframe {timeframe!r}")
    if len(bars) < WARMUP_BARS + 50:
        raise ValueError(f"need at least {WARMUP_BARS + 50} bars, got {len(bars)}")
    cfg = settings or Settings(SYMBOLS=symbol, TIMEFRAMES=timeframe)
    threshold = cfg.MIN_SIGNAL_SCORE if min_score is None else min_score
    deps = PipelineDeps(settings=cfg, calibrator=Calibrator())
    base_ms = TF_MS[timeframe]
    base = [_candle(b) for b in bars]
    higher = {tf: HigherTimeframe(bars, tf) for tf in HIGHER if TF_MS[tf] > base_ms}
    higher_candles = {tf: {} for tf in higher}  # cache: bar open time -> Candle

    trades: list[Trade] = []
    skipped = analysed = below_score = 0
    i = WARMUP_BARS
    while i < len(bars) - 2:
        close_ms = bars[i]["time"] + base_ms
        series = {timeframe: Series(symbol=symbol, timeframe=timeframe, candles=base[max(0, i - 299):i + 1])}
        for tf, htf in higher.items():
            cs = [higher_candles[tf].setdefault(b["time"], _candle(b)) for b in htf.closed_by(close_ms)]
            if len(cs) >= 60:
                series[tf] = Series(symbol=symbol, timeframe=tf, candles=cs)
        snap = MarketSnapshot(symbol=symbol, series=series, pip_size=pip_size, source="backtest",
                              received_at=close_ms + 1, last_tick_ms=close_ms)
        result = await analyse(snap, deps)
        analysed += 1
        sig = result.signal
        if sig is None or sig.levels is None or sig.direction.value == "FLAT":
            i += step
            continue
        strength = abs(sig.raw_score or 0.0)
        if Orchestrator._score_from_raw(strength) < threshold:
            below_score += 1
            i += step
            continue
        direction = sig.direction.value
        fut = bars[i + 1:i + 1 + max_hold]
        sim = simulate_trade(direction, fut[0:], fill_open=fut[0]["open"], stop=sig.levels.stop_loss,
                             target=sig.levels.take_profit, cost_frac=cost_bps / 10_000.0, max_hold=max_hold)
        if sim is None:
            skipped += 1
            i += step
            continue
        fill, reason, exit_price, held = sim
        trades.append(Trade(bars[i + 1]["time"], direction, fill, sig.levels.stop_loss, sig.levels.take_profit,
                            exit_price, reason, held, round(r_multiple(direction, fill, sig.levels.stop_loss, exit_price), 4),
                            strength))
        i += max(step, held + 1)  # one trade at a time, like the engine's one live signal per symbol

    cut = int(len(trades) * split)
    in_sample, out_sample = trades[:cut], trades[cut:]
    all_m = metrics(trades)
    return {
        "symbol": symbol, "timeframe": timeframe, "bars": len(bars),
        "from": bars[0]["time"], "to": bars[-1]["time"],
        "settings": {"costBps": cost_bps, "minScore": threshold, "step": step, "maxHoldBars": max_hold,
                     "split": split, "pipSize": pip_size},
        "analysed": analysed, "belowScore": below_score, "untakeable": skipped,
        "all": all_m, "inSample": metrics(in_sample), "outOfSample": metrics(out_sample),
        "verdict": verdict_text(all_m), "verdictOutOfSample": verdict_text(metrics(out_sample)),
        "byStrength": _by_strength(trades),
        "trades": [t.as_dict() for t in trades],
        "notRepresented": ["Monte Carlo / Bayesian / statistical layers", "ensemble veto", "gold desk",
                           "session filter", "news and COT", "real fills and requotes"],
    }


def _by_strength(trades: list[Trade]) -> list[dict]:
    """Does a stronger call actually do better? The question calibration needs answered."""
    edges = [0.0, 0.3, 0.5, 0.7, 1.01]
    out = []
    for lo, hi in itertools.pairwise(edges):
        group = [t for t in trades if lo <= t.strength < hi]
        m = metrics(group)
        out.append({"strength": f"{lo:.1f}-{min(hi, 1.0):.1f}", "trades": m["trades"],
                    "winRate": m["winRate"], "avgR": m["avgR"]})
    return out


def _print(rep: dict[str, Any]) -> None:
    def line(label: str, m: dict) -> str:
        if not m["trades"]:
            return f"  {label:<14} no trades"
        pf = "n/a" if m["profitFactor"] is None else f"{m['profitFactor']:.2f}"
        return (f"  {label:<14} {m['trades']:>4} trades | win {m['winRate']:.0%} | avg {m['avgR']:+.3f}R | "
                f"total {m['totalR']:+.1f}R | profit factor {pf} | worst drawdown {m['maxDrawdownR']:.1f}R | "
                f"longest losing run {m['longestLosingStreak']}")
    s = rep["settings"]
    print(f"\n{rep['symbol']} {rep['timeframe']}: {rep['bars']} bars | cost {s['costBps']} bps round trip | "
          f"min score {s['minScore']:.0f} | {rep['analysed']} analyses, {rep['belowScore']} below score, "
          f"{rep['untakeable']} untakeable")
    print(line("all", rep["all"]))
    print(line("first part", rep["inSample"]))
    print(line("unseen part", rep["outOfSample"]))
    print("\nBy strength of call:")
    for g in rep["byStrength"]:
        print(f"  {g['strength']:<8} {g['trades']:>4} trades" + ("" if not g["trades"] else f" | win {g['winRate']:.0%} | avg {g['avgR']:+.3f}R"))
    print(f"\nVerdict (all): {rep['verdict']}\nVerdict (unseen part): {rep['verdictOutOfSample']}")
    print("\nNot represented here: " + "; ".join(rep["notRepresented"]) + ".\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--timeframe", default="M15")
    ap.add_argument("--cost-bps", type=float, default=3.0, help="round-trip spread+slippage in basis points of price")
    ap.add_argument("--min-score", type=float, default=None, help="default: the engine's MIN_SIGNAL_SCORE")
    ap.add_argument("--step", type=int, default=1, help="analyse every Nth bar (faster, fewer chances)")
    ap.add_argument("--max-hold", type=int, default=96, help="bars before an open trade is closed at market")
    ap.add_argument("--split", type=float, default=0.7, help="share of trades in the first part; the rest is unseen")
    ap.add_argument("--pip-size", type=float, default=0.0001)
    ap.add_argument("--out", help="write the full report (with every trade) as JSON")
    a = ap.parse_args(argv)
    bars, rejected = load_csv(a.csv)
    if rejected:
        print(f"note: {rejected} malformed rows were dropped", file=sys.stderr)
    rep = asyncio.run(run_backtest(bars, a.symbol.upper(), a.timeframe.upper(), cost_bps=a.cost_bps,
                                   min_score=a.min_score, step=a.step, max_hold=a.max_hold,
                                   split=a.split, pip_size=a.pip_size))
    _print(rep)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(rep, fh, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
