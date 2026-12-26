from datetime import UTC, datetime
from types import SimpleNamespace

from scanner.service import ChartScanner


def _ms(day, hour):
    return int(datetime(2026, 12, day, hour, tzinfo=UTC).timestamp() * 1000)


def test_no_setups_from_a_shut_market_even_with_a_fresh_quote():
    for now, gold in ((_ms(26, 12), False), (_ms(23, 12), True)):      # Saturday, then Wednesday
        quote = {"source": "tradingview", "atMs": now, "price": 1.0}
        scanner = SimpleNamespace(fm=SimpleNamespace(store=SimpleNamespace(last_prices={"XAUUSD": quote, "BTCUSDT": quote})))
        assert ChartScanner._quotable(scanner, "XAUUSD", now) is gold
        assert ChartScanner._quotable(scanner, "BTCUSDT", now) is True
