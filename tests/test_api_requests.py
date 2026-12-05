"""Typed request bodies and the EA tick parser (pure, no app)."""

import pytest
from pydantic import ValidationError

from contracts.api_requests import (
    EaBalanceRequest,
    OutcomeRequest,
    PushSubscribeRequest,
    parse_ea_tick,
)


# ------------------------------------------------------------ EA tick parser
def test_real_ea_payload_becomes_the_mid_price():
    # exactly what mt5/OmniceeEA.mq5 sends: bid, ask and a send-time timestamp
    t = parse_ea_tick({"symbol": "EURUSD", "bid": 1.1000, "ask": 1.1002, "timestamp": 1800000000000})
    assert t is not None and t.symbol == "EURUSD"
    assert t.price == pytest.approx(1.1001) and t.bid == 1.1 and t.ask == 1.1002


def test_symbol_is_normalised_and_bid_alone_is_used():
    t = parse_ea_tick({"symbol": " xauusd ", "bid": "2650.5"})
    assert t is not None and t.symbol == "XAUUSD" and t.price == 2650.5 and t.ask is None


def test_explicit_price_wins_over_bid_ask():
    t = parse_ea_tick({"symbol": "EURUSD", "price": 1.2, "bid": 1.1, "ask": 1.1002})
    assert t is not None and t.price == 1.2


@pytest.mark.parametrize("row", [
    None, "EURUSD", 5, [], {},                                   # not a tick
    {"symbol": "EURUSD"},                                        # no price at all
    {"symbol": "EURUSD", "ask": 1.1},                            # ask only: no bid to anchor on
    {"symbol": "EURUSD", "bid": 1.1002, "ask": 1.1000},          # crossed quote
    {"symbol": "EURUSD", "bid": 0, "ask": 0},
    {"symbol": "EURUSD", "bid": -1.1},
    {"symbol": "EURUSD", "bid": float("nan")},
    {"symbol": "EURUSD", "bid": float("inf")},
    {"symbol": "EURUSD", "bid": "nan"},
    {"symbol": "EURUSD", "bid": True},                           # a bool is not a number
    {"symbol": "EURUSD", "bid": "abc"},
    {"symbol": 123, "bid": 1.1},
    {"symbol": "", "bid": 1.1},
    {"symbol": "EUR USD", "bid": 1.1},
    {"symbol": "X" * 40, "bid": 1.1},
])
def test_unreadable_rows_are_refused_not_guessed(row):
    assert parse_ea_tick(row) is None


def test_a_bad_ask_does_not_poison_a_good_bid():
    t = parse_ea_tick({"symbol": "EURUSD", "bid": 1.1, "ask": "junk"})
    assert t is not None and t.price == 1.1 and t.ask is None


# ------------------------------------------------------------- EA balance
@pytest.mark.parametrize("bad", [0, -5, "nan", float("nan"), float("inf"), None, "abc"])
def test_balance_must_be_positive_and_finite(bad):
    with pytest.raises(ValidationError):
        EaBalanceRequest(balance=bad)


def test_unreported_account_figures_stay_none_never_zero():
    m = EaBalanceRequest(balance=10_000)
    assert m.equity is None and m.margin is None and m.freeMargin is None


def test_balance_accepts_the_eas_numeric_form():
    m = EaBalanceRequest.model_validate(
        {"balance": 10000.5, "equity": "10010.25", "margin": 1, "freeMargin": 2, "extra": "x"})
    assert m.balance == 10000.5 and m.equity == 10010.25


def test_equity_cannot_be_nan():
    with pytest.raises(ValidationError):
        EaBalanceRequest(balance=1, equity=float("nan"))


# --------------------------------------------------------------- outcomes
def test_outcome_is_case_insensitive_and_pnl_optional():
    o = OutcomeRequest(signalId="s1", outcome=" win ")
    assert o.outcome == "WIN" and o.pnlPct is None


@pytest.mark.parametrize("body", [
    {"signalId": "", "outcome": "WIN"}, {"signalId": "s", "outcome": "MAYBE"},
    {"signalId": "s"}, {"outcome": "WIN"}, {"signalId": "s", "outcome": "WIN", "pnlPct": "nan"},
    {"signalId": "s", "outcome": "WIN", "pnlPct": float("inf")},
    {"signalId": "s" * 200, "outcome": "WIN"},
])
def test_bad_outcomes_are_refused(body):
    with pytest.raises(ValidationError):
        OutcomeRequest.model_validate(body)


# ------------------------------------------------------------------- push
SUB = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "k1", "auth": "k2"},
       "expirationTime": None}


def test_push_subscribe_accepts_wrapped_and_bare():
    wrapped = PushSubscribeRequest.model_validate({"subscription": SUB})
    bare = PushSubscribeRequest.model_validate(SUB)
    assert wrapped.subscription == bare.subscription


@pytest.mark.parametrize("sub", [
    {**SUB, "endpoint": "http://insecure.example/x"},
    {"endpoint": SUB["endpoint"]},
    {**SUB, "keys": {"p256dh": "only"}},
    {**SUB, "keys": "nope"},
    {**SUB, "endpoint": "https://" + "a" * 3000},
])
def test_invalid_push_subscriptions_are_refused(sub):
    with pytest.raises(ValidationError):
        PushSubscribeRequest.model_validate({"subscription": sub})
