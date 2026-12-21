import calendar

import pytest

from risk.stack import SessionFilter


def test_every_liquidity_curve_covers_all_24_hours():
    for name, curve in SessionFilter.LIQUIDITY.items():
        assert len(curve) == 24, f"{name} has {len(curve)} hourly values; hours past the end crashed analysis"


@pytest.mark.parametrize("symbol", ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "USOIL", "UUP", "BTCUSDT", "ETHUSDT"])
def test_session_check_works_in_every_hour_of_a_weekday(symbol):
    sf = SessionFilter()
    for hour in range(24):
        ts_ms = calendar.timegm((2026, 12, 16, hour, 30, 0)) * 1000  # a Wednesday
        out = sf.check(symbol, ts_ms=ts_ms)
        assert "allowed" in out and "multiplier" in out
