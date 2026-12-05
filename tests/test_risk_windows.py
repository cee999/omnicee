"""Daily/weekly circuit-breaker windows and position-size rounding.

The weekly loss total used to accumulate forever, so any account that ever
lost 7% net across its whole history was locked out permanently (and the lock
survived restarts). Sizing used to round to the *nearest* lot, which could
exceed the risk budget or approve a zero-size trade.
"""

import calendar
import time

import pytest

from risk.stack import DrawdownGuard, PositionSizer

_REAL_GMTIME = time.gmtime


@pytest.fixture
def clock(monkeypatch):
    """Control the UTC time the guard sees: ``clock.set(2027, 3, 1, 12)``."""
    class Clock:
        def set(self, y, mo, d, h=12):
            epoch = calendar.timegm((y, mo, d, h, 0, 0))
            monkeypatch.setattr(time, "gmtime", lambda *a: _REAL_GMTIME(*(a or (epoch,))))
    c = Clock()
    c.set(2027, 3, 1)  # a Monday
    return c


def test_weekly_loss_accumulates_within_the_week(clock):
    g = DrawdownGuard(max_daily_loss_pct=3.0, weekly_loss_limit_pct=7.0, max_consec_loss=99)
    for day in (1, 2, 3):                      # Mon-Wed, -2.5% each
        clock.set(2027, 3, day)
        g.record(-2.5, False)
    assert g.weekly_pnl == pytest.approx(-7.5)
    assert g.evaluate()["allowed"] is False
    assert g.state == "OPEN"


def test_weekly_breaker_clears_when_the_next_week_starts(clock):
    g = DrawdownGuard(max_daily_loss_pct=3.0, weekly_loss_limit_pct=7.0, max_consec_loss=99)
    for day in (1, 2, 3):
        clock.set(2027, 3, day)
        g.record(-2.5, False)
    assert g.state == "OPEN"
    clock.set(2027, 3, 8)                      # next Monday
    out = g.evaluate()
    assert g.weekly_pnl == 0.0
    assert out["allowed"] is True and g.state == "CLOSED"


def test_losses_in_different_weeks_do_not_add_up(clock):
    g = DrawdownGuard(max_daily_loss_pct=3.0, weekly_loss_limit_pct=7.0, max_consec_loss=99)
    for week_start in (1, 8, 15, 22):          # four weeks of -2.5%: -10% in total
        clock.set(2027, 3, week_start)
        g.record(-2.5, False)
        assert g.state != "OPEN"
    assert g.weekly_pnl == pytest.approx(-2.5)


def test_same_day_of_year_in_a_new_year_is_a_new_day(clock):
    clock.set(2026, 3, 1)                      # day-of-year 60 ...
    g = DrawdownGuard()
    g.record(-1.0, False)
    clock.set(2027, 3, 1)                      # ... and 60 again a year later
    g.evaluate()
    assert g.daily_pnl == 0.0 and g.trades_today == 0


def test_state_roundtrip_keeps_the_week_in_force(clock):
    g = DrawdownGuard(weekly_loss_limit_pct=7.0)
    g.record(-3.0, False)
    clock.set(2027, 3, 3)                      # same week, after a restart
    restored = DrawdownGuard(weekly_loss_limit_pct=7.0)
    restored.load_dict(g.to_dict())
    assert restored.weekly_pnl == pytest.approx(-3.0)


def test_state_saved_in_an_earlier_week_is_not_carried_over(clock):
    g = DrawdownGuard(weekly_loss_limit_pct=7.0)
    g.record(-6.0, False)
    saved = g.to_dict()
    clock.set(2027, 3, 9)                      # restart the following week
    restored = DrawdownGuard(weekly_loss_limit_pct=7.0)
    restored.load_dict(saved)
    assert restored.weekly_pnl == 0.0
    assert restored.evaluate()["allowed"] is True


def test_legacy_state_without_week_marker_drops_the_lifetime_total(clock):
    legacy = {"dailyPnl": 0.0, "weeklyPnl": -9.0, "tradesToday": 0, "consecLoss": 0,
              "peakBalance": 10_000.0, "balance": 10_000.0, "day": 60}
    g = DrawdownGuard(weekly_loss_limit_pct=7.0)
    g.load_dict(legacy)
    assert g.weekly_pnl == 0.0
    assert g.state == "CLOSED"


# ------------------------------------------------------------------ sizing
@pytest.mark.parametrize("balance", [100, 1_000, 25_000])
@pytest.mark.parametrize("symbol,entry,dist", [
    ("BTCUSDT", 60_000, 5_000), ("BTCUSDT", 60_000, 1_500), ("BTCUSDT", 60_000, 700),
    ("ETHUSDT", 3_000, 90), ("XAUUSD", 2_400, 2.5), ("EURUSD", 1.1, 0.0123),
])
def test_filled_risk_never_exceeds_the_budget(balance, symbol, entry, dist):
    out = PositionSizer(balance, 1.0).size(symbol, entry, entry - dist)
    budget = balance * 0.01
    if out["approved"]:
        assert out["positionSize"] > 0
        assert out["positionSize"] * dist <= budget + 1e-9
    else:
        assert out["positionSize"] == 0 and out["reason"]


def test_budget_below_one_lot_is_refused_not_approved_at_zero():
    out = PositionSizer(100, 1.0).size("BTCUSDT", 60_000, 55_000)   # $1 budget, $5k stop
    assert out["approved"] is False
    assert out["positionSize"] == 0
    assert "minimum lot" in out["reason"]


def test_size_has_no_float_noise():
    out = PositionSizer(1_000, 1.0).size("ETHUSDT", 3_000, 2_900)   # 10 / 100 = 0.1
    assert out["positionSize"] == 0.1


def test_risk_floor_never_exceeds_the_configured_risk():
    out = PositionSizer(1_000, 0.1).size("XAUUSD", 2_400, 2_380)
    assert out["sizing"]["effectiveRiskPct"] == pytest.approx(0.1)


def test_risk_floor_still_applies_below_it_when_configured_higher():
    out = PositionSizer(1_000, 0.5).size("XAUUSD", 2_400, 2_380, session_mult=0.3)
    assert out["sizing"]["effectiveRiskPct"] == pytest.approx(0.25)
