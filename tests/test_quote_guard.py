"""Quote integrity: which ticks may become the price (and therefore candle data)."""

from __future__ import annotations

import pytest

from feeds.quote_guard import (
    FRESH_MS,
    MAX_TICK_AGE_MS,
    REFERENCE_HOLD_MS,
    QuoteGuard,
    Reason,
    tolerance_pct,
)

NOW = 2_000_000_000_000


def row(price=1.1000, source="deriv", age=1_000):
    return {"price": price, "source": source, "atMs": NOW - age}


def check(price, source, prev, ts=None, symbol="EURUSD", g=None):
    return (g or QuoteGuard()).check(symbol, price, source, ts, prev, now_ms=NOW)


# ------------------------------------------------------------ basic accept
def test_first_tick_is_accepted():
    assert check(1.1, "deriv", None).accept


def test_same_source_is_never_second_guessed_even_on_a_huge_move():
    assert check(1.2, "deriv", row(1.1, "deriv")).accept   # +9 %: a real flash move, not ours to veto


def test_accepts_a_close_price_from_another_source():
    assert check(1.1002, "biquote", row(1.1, "deriv")).accept


# ----------------------------------------------------- rule 1: market time
def test_tick_with_old_market_time_is_stale():
    v = check(1.1, "yahoo", None, ts=NOW - MAX_TICK_AGE_MS - 1)
    assert not v.accept and v.reason is Reason.STALE_TICK


def test_tick_at_the_age_limit_is_still_accepted():
    assert check(1.1, "yahoo", None, ts=NOW - MAX_TICK_AGE_MS).accept


def test_tick_from_the_future_is_rejected_but_small_skew_is_fine():
    assert check(1.1, "x", None, ts=NOW + 5_000).accept
    v = check(1.1, "x", None, ts=NOW + 60_000)
    assert not v.accept and v.reason is Reason.FUTURE_TICK


def test_stale_check_applies_even_with_no_incumbent_price():
    assert not check(1.1, "yahoo", None, ts=NOW - 3_600_000).accept


# ------------------------------------------------ rule 2: reference sources
@pytest.mark.parametrize("src", ["frankfurter", "exchangerate", "stockdata", "fred", "treasury"])
def test_reference_source_cannot_overwrite_a_fresh_live_quote(src):
    v = check(1.1001, src, row(1.1, "deriv", age=REFERENCE_HOLD_MS - 1))
    assert not v.accept and v.reason is Reason.REFERENCE_FALLBACK


def test_reference_source_may_fill_a_gap():
    assert check(1.1, "frankfurter", row(1.1, "deriv", age=REFERENCE_HOLD_MS + 1)).accept
    assert check(1.1, "frankfurter", None).accept


def test_reference_rule_does_not_apply_to_live_secondary_sources():
    assert check(1.1001, "biquote", row(1.1, "deriv", age=30_000)).accept


# ------------------------------------------------ rule 3: source mismatch
def test_source_switch_to_a_wildly_different_price_is_rejected():
    v = check(1.2, "yahoo", row(1.1, "deriv"))
    assert not v.accept and v.reason is Reason.SOURCE_MISMATCH and v.deviation_pct > 9


def test_mismatch_boundary_follows_the_symbol_tolerance():
    just_in = 1.1 * (1 + 0.0049)
    just_out = 1.1 * (1 + 0.0051)
    assert check(just_in, "yahoo", row(1.1, "deriv")).accept
    assert not check(just_out, "yahoo", row(1.1, "deriv")).accept


def test_mismatch_only_applies_while_the_incumbent_is_fresh():
    assert check(1.2, "yahoo", row(1.1, "deriv", age=FRESH_MS + 1)).accept   # incumbent died: take the new truth
    assert not check(1.2, "yahoo", row(1.1, "deriv", age=FRESH_MS)).accept


def test_downward_mismatch_is_rejected_too():
    assert not check(1.0, "yahoo", row(1.1, "deriv")).accept


@pytest.mark.parametrize("bad_prev", [
    {"price": 0, "source": "a", "atMs": NOW}, {"price": None, "source": "a", "atMs": NOW},
    {"price": True, "source": "a", "atMs": NOW}, {"price": 1.1, "source": "a", "atMs": None},
    {"price": 1.1, "source": "a"}, {}, {"price": "1.1", "source": "a", "atMs": NOW},
])
def test_an_unusable_incumbent_cannot_veto(bad_prev):
    assert check(5.0, "b", bad_prev).accept


# ---------------------------------------------------------------- tolerance
@pytest.mark.parametrize("symbol,tol", [
    ("EURUSD", 0.5), ("XAUUSD", 0.5), ("USDJPY", 0.5),
    ("BTCUSDT", 1.5), ("ETHUSDT", 1.5), ("USOIL", 1.5), ("UUP", 1.5),
])
def test_tolerance_by_asset_class(symbol, tol):
    assert tolerance_pct(symbol) == tol


# ---------------------------------------------------------------- bookkeeping
def test_rejections_are_counted_and_log_is_rate_limited():
    g = QuoteGuard()
    flags = [g.check("EURUSD", 1.2, "yahoo", None, row(1.1, "deriv"), now_ms=NOW + i).should_log
             for i in range(5)]
    assert flags == [True, False, False, False, False]
    assert g.total_rejected() == 5
    assert g.check("EURUSD", 1.2, "yahoo", None, row(1.1, "deriv", age=61_000),
                   now_ms=NOW + 61_000).accept
    snap = g.snapshot()
    assert snap["total"] == 5 and snap["byReason"] == {"source_mismatch": 5}
    assert snap["detail"] == [{"symbol": "EURUSD", "source": "yahoo",
                               "reason": "source_mismatch", "count": 5}]
    fresh = {"price": 1.1, "source": "deriv", "atMs": NOW + 60_000}   # incumbent is fresh again
    later = g.check("EURUSD", 1.2, "yahoo", None, fresh, now_ms=NOW + 60_001)
    assert not later.accept and later.should_log is True
