"""Edge report: which setups have a measurable edge, and which only look like one.

The scanner studies every setup on every market and timeframe (8 setups x 2 sides x 8 markets
x 4 timeframes is 512 combinations). Test that many and some will look good by pure chance.
A 95% interval per cell does not fix that: roughly 1 in 20 cells clears it with no real edge.

This module applies the standard correction for it (Benjamini-Hochberg false-discovery rate)
and a stability check (is the result positive in BOTH halves of the history, in time order?).
A cell is only called a *survivor* when it passes both. Everything is counted from the
scanner's own cached history; nothing is simulated or smoothed.

Limits, stated plainly because they matter to anyone relying on this:
  * Signals close together in time have overlapping outcomes, so the true number of independent
    trades is below ``n``. Treat borderline cells as unproven.
  * Past frequency is not a forecast. The test measures whether a result is unlikely to be luck.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy.stats import binom

from .core import RR_T1, SETUP_LABELS, summarize

MIN_N = 15          # a cell needs this many past trades to be tested at all
FDR = 0.10          # accepted share of false discoveries among the survivors
HALF_MIN = 6        # each half of the history needs at least this many trades to judge stability
MAX_CELLS = 160     # rows returned; the family counts always cover every tested cell

DISCLOSURE = (
    "Each row is a past-trade count for one setup. Because hundreds of combinations are tested, "
    "some look good by luck, so a row only counts as a survivor if it passes a false-discovery test "
    "and is positive in both halves of its history. Nearby signals overlap, so the true number of "
    "independent trades is lower than shown. Past results are not a forecast."
)


def p_value(wins: int, n: int, base_hit: float | None) -> float | None:
    """One-sided chance of at least ``wins`` hits in ``n`` trades if the setup had no edge over baseline."""
    if base_hit is None or n <= 0:
        return None
    p0 = min(max(base_hit, 1e-6), 1 - 1e-6)
    return float(binom.sf(wins - 1, n, p0))


def benjamini_hochberg(pvals: list[float], q: float = FDR) -> list[bool]:
    """True for every hypothesis rejected at false-discovery rate ``q`` (step-up procedure)."""
    m = len(pvals)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: pvals[i])
    cutoff = -1
    for rank, i in enumerate(order, start=1):
        if pvals[i] <= q * rank / m:
            cutoff = rank
    keep = [False] * m
    for rank, i in enumerate(order, start=1):
        if rank <= cutoff:
            keep[i] = True
    return keep


def _stable(results: list[float]) -> bool | None:
    half = len(results) // 2
    if half < HALF_MIN:
        return None
    return bool(np.mean(results[:half]) > 0 and np.mean(results[half:]) > 0)


def _cell(results: list[float], base: list[float]) -> dict[str, Any]:
    s = summarize(results, base)
    s["pValue"] = p_value(s["wins"], s["n"], s["baselineHitRate"])
    s["stable"] = _stable(results)
    return s


def _label(key: str) -> tuple[str, str, str]:
    setup, _, side = key.partition(":")
    return setup, SETUP_LABELS.get(setup, setup.replace("_", " ").title()), "BUY" if side == "L" else "SELL"


def _mark(cells: list[dict[str, Any]]) -> dict[str, int]:
    testable = [c for c in cells if c["n"] >= MIN_N and c["pValue"] is not None]
    keep = benjamini_hochberg([c["pValue"] for c in testable])
    for c in cells:
        c["survivor"] = False
    for c, k in zip(testable, keep, strict=True):
        c["survivor"] = bool(k and c["stable"] is True and (c["edgeR"] or 0) > 0)
    return {
        "tested": len(testable),
        "survivors": sum(1 for c in cells if c["survivor"]),
        "looksGood": sum(1 for c in testable if c["verdict"] == "supportive"),
        "tooFewTrades": len(cells) - len(testable),
    }


def _order(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(cells, key=lambda c: (not c["survivor"], -(c["edgeR"] if c["edgeR"] is not None else -9), -c["n"]))


def edge_report(cache: dict[tuple[str, str], dict[str, Any]], as_of: int = 0) -> dict[str, Any]:
    """``cache`` is the scanner's {(symbol, timeframe): {"study": ...}} map of closed-bar studies."""
    cells: list[dict[str, Any]] = []
    pool_events: dict[tuple[str, str], list[float]] = {}
    pool_base: dict[tuple[str, str], list[float]] = {}
    for (symbol, tf), entry in cache.items():
        study = entry["study"]
        for key, rs in study["events"].items():
            setup, label, side = _label(key)
            cell = _cell(rs, study["base"]["L" if side == "BUY" else "S"])
            cells.append({"symbol": symbol, "timeframe": tf, "setup": setup, "label": label, "direction": side, **cell})
            pool_events.setdefault((tf, key), []).extend(rs)
        for d, rs in study["base"].items():
            pool_base.setdefault((tf, d), []).extend(rs)
    family = _mark(cells)

    pooled: list[dict[str, Any]] = []
    for (tf, key), rs in pool_events.items():
        setup, label, side = _label(key)
        cell = _cell(rs, pool_base.get((tf, "L" if side == "BUY" else "S"), []))
        pooled.append({"symbol": "ALL", "timeframe": tf, "setup": setup, "label": label, "direction": side, **cell})
    pooled_family = _mark(pooled)

    return {
        "ok": True, "asOf": as_of, "targetR": RR_T1, "fdr": FDR, "minTrades": MIN_N,
        "family": family, "pooledFamily": pooled_family,
        "cells": _order([c for c in cells if c["n"] >= MIN_N])[:MAX_CELLS],
        "pooled": _order([c for c in pooled if c["n"] >= MIN_N]),
        "series": len({s for s, _ in cache}), "disclosure": DISCLOSURE,
    }
