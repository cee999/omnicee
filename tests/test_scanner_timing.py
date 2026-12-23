"""Keeping setups on time."""

from scanner.service import ChartScanner


def test_late_only_when_price_ran_toward_the_target():
    o = {"entry": 100.0, "stop": 98.0, "direction": "BUY"}
    assert ChartScanner._late({**o, "price": 101.5})
    assert not ChartScanner._late({**o, "price": 100.5})
    assert not ChartScanner._late({**o, "price": 99.0})
