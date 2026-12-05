"""Harmonic (XABCD) detector: right shape, right direction, fresh only.

A harmonic completes at D, so D decides direction: a pattern ending on a swing
LOW is a buy zone, one ending on a swing HIGH is a sell zone. These tests build
textbook patterns from exact ratios and assert both the name and the side.
"""

from __future__ import annotations

import itertools

import numpy as np
import pytest

from agents.pattern import _harmonics, _zigzag

XA = 100.0
LEG = 10  # bars per leg, strictly monotone so every swing is one clean pivot


def _points(ab: float, bc: float, ad: float, bullish: bool) -> list[float]:
    """X, A, B, C, D from ratios. Bullish = X low, A high, D low."""
    x, a = 100.0, 200.0
    b = a - ab * XA
    c = b + bc * (a - b)
    d = a - ad * XA
    pts = [x, a, b, c, d]
    return pts if bullish else [300.0 - p for p in pts]


def _series(pts: list[float], tail: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, float]:
    path: list[float] = []
    for p0, p1 in itertools.pairwise(pts):
        path += list(np.linspace(p0, p1, LEG, endpoint=False))
    path.append(pts[-1])
    lead = [pts[0] + (pts[1] - pts[0]) * 0.02 * k for k in range(12, 0, -1)]  # makes X a real pivot
    if tail is None:
        tail = np.linspace(pts[-1], pts[-1] + (pts[3] - pts[-1]) * 0.03, 5)[1:]  # 3+ confirming bars
    p = np.array(lead + path + list(tail))
    return p + 0.01, p - 0.01, float(p[-1])


PATTERNS = [
    ("gartley", 0.618, 0.618, 0.786),
    ("bat", 0.45, 0.618, 0.886),
    ("butterfly", 0.786, 0.5, 1.272),
    ("crab", 0.5, 0.618, 1.618),
]


@pytest.mark.parametrize("name,ab,bc,ad", PATTERNS)
def test_bullish_pattern_scores_long_only(name, ab, bc, ad):
    hi, lo, price = _series(_points(ab, bc, ad, bullish=True))
    assert _harmonics(hi, lo, price) == (3.0, 0.0, [name])


@pytest.mark.parametrize("name,ab,bc,ad", PATTERNS)
def test_bearish_mirror_scores_short_only(name, ab, bc, ad):
    hi, lo, price = _series(_points(ab, bc, ad, bullish=False))
    assert _harmonics(hi, lo, price) == (0.0, 3.0, [name])


def test_old_inverted_geometry_is_not_a_pattern():
    # H-L-H-L-H with D a new high at 1.786 x XA from X. The previous detector
    # scored this a bullish gartley: a sell-side shape traded long.
    pts = [200.0, 100.0, 161.8, 123.6, 278.6]
    hi, lo, price = _series(pts)
    assert _harmonics(hi, lo, price) == (0.0, 0.0, [])


def test_ratios_off_by_more_than_tolerance_do_nothing():
    hi, lo, price = _series(_points(0.618, 0.618, 0.70, bullish=True))  # 0.70 is no pattern's D
    assert _harmonics(hi, lo, price) == (0.0, 0.0, [])


def test_stale_pattern_is_ignored():
    pts = _points(0.618, 0.618, 0.786, bullish=True)
    # 30 bars drift up from D (price stays inside the band): D is older than the cutoff
    tail = np.linspace(pts[-1], pts[-1] + 10.0, 31)[1:]
    hi, lo, price = _series(pts, tail)
    assert _harmonics(hi, lo, price) == (0.0, 0.0, [])


def test_pattern_that_already_ran_is_ignored():
    pts = _points(0.618, 0.618, 0.786, bullish=True)
    tail = np.linspace(pts[-1], pts[-1] + 0.4 * XA, 9)[1:]  # 40% of XA away from D, within 20 bars
    hi, lo, price = _series(pts, tail)
    assert _harmonics(hi, lo, price) == (0.0, 0.0, [])


def test_pattern_broken_through_d_is_invalidated():
    pts = _points(0.618, 0.618, 0.786, bullish=True)
    hi, lo, _ = _series(pts)
    assert _harmonics(hi, lo, pts[-1] - 0.2 * XA) == (0.0, 0.0, [])


def test_thin_data_is_neutral():
    hi, lo, price = _series(_points(0.618, 0.618, 0.786, bullish=True))
    assert _harmonics(hi[:25], lo[:25], price) == (0.0, 0.0, [])


def test_zigzag_alternates_and_keeps_the_extreme_of_repeated_swings():
    hi = np.array([1, 2, 3, 4, 9, 8, 7, 8, 12, 5, 4, 3, 2, 1, 0, 1, 2, 3], dtype=float)  # 9 and 12 are adjacent swing highs
    lo = hi - 0.5
    sides = [s for _, s, _ in _zigzag(hi, lo)]
    assert all(a != b for a, b in itertools.pairwise(sides))
    highs = [p for _, s, p in _zigzag(hi, lo) if s == "H"]
    assert highs == [12.0]  # the two highs collapsed to the higher one
