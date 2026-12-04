"""Weekly market calendar: DST-correct boundaries and the dead-feed-is-not-excused rule."""

from datetime import UTC, datetime

import pytest

from contracts.api_v1 import QuoteStatus
from services.market_hours import (
    closure_explains_age,
    is_open,
    last_weekly_close_ms,
    schedule_for,
)
from services.v1_mapper import map_quote


def ms(*a: int) -> int:
    return int(datetime(*a, tzinfo=UTC).timestamp() * 1000)


MAX_AGE = 90_000


@pytest.mark.parametrize("sym,expected", [
    ("BTCUSDT", "continuous"), ("ETHUSDT", "continuous"),
    ("EURUSD", "weekly_fx"), ("USDJPY", "weekly_fx"), ("XAUUSD", "weekly_fx"),
    ("XAGUSD", "weekly_fx"), ("USOIL", "weekly_fx"), ("eurusd", "weekly_fx"),
    ("AAPL", None), ("USDT", None), ("ABCDEF", None), ("EUREUR", None), ("", None),
])
def test_schedule_classification(sym, expected):
    assert schedule_for(sym) == expected


def test_winter_boundary_is_2200_utc():
    # 2027-01-15 is a Friday, EST (UTC-5): 17:00 ET == 22:00 UTC
    assert is_open("EURUSD", ms(2027, 1, 15, 21, 59)) is True
    assert is_open("EURUSD", ms(2027, 1, 15, 22, 0)) is False


def test_summer_boundary_is_2100_utc():
    # 2026-07-10 is a Friday, EDT (UTC-4): 17:00 ET == 21:00 UTC
    assert is_open("EURUSD", ms(2026, 7, 10, 20, 59)) is True
    assert is_open("EURUSD", ms(2026, 7, 10, 21, 0)) is False


def test_sunday_reopen_boundary_winter():
    assert is_open("XAUUSD", ms(2027, 1, 17, 21, 59)) is False
    assert is_open("XAUUSD", ms(2027, 1, 17, 22, 0)) is True


def test_midweek_open_and_saturday_closed():
    assert is_open("GBPUSD", ms(2027, 1, 13, 12)) is True
    assert is_open("GBPUSD", ms(2027, 1, 16, 12)) is False


def test_crypto_never_closed_and_unknown_is_none():
    assert is_open("BTCUSDT", ms(2027, 1, 16, 12)) is True
    assert is_open("AAPL", ms(2027, 1, 16, 12)) is None


def test_last_close_is_previous_friday():
    close = last_weekly_close_ms("EURUSD", ms(2027, 1, 16, 12))
    assert close == ms(2027, 1, 15, 22, 0)
    # Friday morning: this week's close is still ahead, so the last one is a week back
    assert last_weekly_close_ms("EURUSD", ms(2027, 1, 15, 9)) == ms(2027, 1, 8, 22, 0)
    assert last_weekly_close_ms("BTCUSDT", ms(2027, 1, 16, 12)) is None


SAT = ms(2027, 1, 16, 12)
CLOSE = ms(2027, 1, 15, 22, 0)


def test_closure_explains_a_tick_from_just_before_close():
    assert closure_explains_age("EURUSD", CLOSE - 5_000, SAT, MAX_AGE) is True


def test_closure_does_not_excuse_a_feed_that_died_midweek():
    wed = ms(2027, 1, 13, 12)
    assert closure_explains_age("EURUSD", wed, SAT, MAX_AGE) is False


def test_closure_never_excuses_unknown_arrival_or_open_market():
    assert closure_explains_age("EURUSD", None, SAT, MAX_AGE) is False
    assert closure_explains_age("EURUSD", ms(2027, 1, 13, 11), ms(2027, 1, 13, 12), MAX_AGE) is False
    assert closure_explains_age("BTCUSDT", CLOSE - 1_000, SAT, MAX_AGE) is False


def test_quote_mapping_weekend_explained_vs_dead_feed():
    fresh_before_close = {"price": 1.1, "atMs": CLOSE - 3_000, "source": "mt5"}
    r = map_quote("EURUSD", fresh_before_close, SAT, MAX_AGE)
    assert r.status is QuoteStatus.STALE            # status contract is unchanged
    assert r.market_open is False and r.closure_explains_age is True

    dead = {"price": 1.1, "atMs": ms(2027, 1, 13, 12), "source": "mt5"}
    r = map_quote("EURUSD", dead, SAT, MAX_AGE)
    assert r.status is QuoteStatus.STALE
    assert r.market_open is False and r.closure_explains_age is False


def test_live_quote_never_flagged_as_closure_explained():
    r = map_quote("EURUSD", {"price": 1.1, "atMs": SAT - 1_000}, SAT, MAX_AGE)
    assert r.status is QuoteStatus.LIVE and r.closure_explains_age is False


def test_no_data_reports_calendar_but_is_never_excused():
    r = map_quote("EURUSD", None, SAT, MAX_AGE)
    assert r.status is QuoteStatus.NO_DATA and r.market_open is False
    assert r.closure_explains_age is False
