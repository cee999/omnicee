"""Risk state is fed by real outcomes/balance and survives a restart."""

from risk.stack import DrawdownGuard, PositionSizer


def test_losses_trip_the_circuit_breaker():
    g = DrawdownGuard(max_consec_loss=3)
    for _ in range(3):
        g.record(-0.5, False)
    assert g.state == "OPEN"
    assert g.evaluate()["allowed"] is False


def test_break_even_counts_as_trade_but_keeps_streak():
    g = DrawdownGuard()
    g.record(-0.5, False)
    g.record(0.0, None)
    assert g.consec_loss == 1
    assert g.trades_today == 2


def test_state_roundtrip_survives_restart():
    g = DrawdownGuard()
    g.set_balance(10_000)
    g.record(-1.0, False)
    restored = DrawdownGuard()
    restored.load_dict(g.to_dict())
    assert restored.consec_loss == 1
    assert restored.daily_pnl == -1.0
    assert restored.peak_balance == 10_000


def test_sizer_refuses_without_a_real_balance():
    out = PositionSizer(0.0, 1.0).size("EURUSD", 1.1000, 1.0950)
    assert out["approved"] is False
    assert "balance unknown" in out["reason"]
