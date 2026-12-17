"""Request bodies for the mutating ``/api`` routes.

These replace ``body: dict[str, Any]`` so that ``/openapi.json`` describes what
each route accepts and malformed input is rejected with a 422 *before* any side
effect. Rules shared by every model:

* Unknown fields are ignored (the MT5 EA and the dashboard may send extras).
* Numbers must be finite. ``NaN`` and ``inf`` pass naive ``<= 0`` guards, so they
  are refused at the boundary rather than at every call site.
* A missing number stays missing (``None``); it is never defaulted to ``0``.
"""

from __future__ import annotations

import math
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

SYMBOL_RE = re.compile(r"^[A-Z0-9._-]{1,24}$")
MAX_EA_TICKS = 100

Finite = Annotated[float, Field(allow_inf_nan=False)]
PositiveFinite = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class _Req(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


# ------------------------------------------------------------------- auth
class EmailRequest(_Req):
    email: str = Field(min_length=3, max_length=254)


class EmailVerify(_Req):
    email: str = Field(min_length=3, max_length=254)
    code: str = Field(min_length=1, max_length=16)


class LogoutRequest(_Req):
    """Optional: the dashboard logs out with its session header and no body."""

    token: str | None = Field(default=None, max_length=512)


# ------------------------------------------------------------------- push
class PushKeys(_Req):
    p256dh: str = Field(min_length=1, max_length=256)
    auth: str = Field(min_length=1, max_length=64)


class PushSubscription(_Req):
    endpoint: Annotated[str, StringConstraints(min_length=9, max_length=2048, pattern=r"^https://")]
    keys: PushKeys
    expirationTime: float | None = None


class PushSubscribeRequest(_Req):
    """Accepts ``{subscription: {...}}`` (the dashboard) or the bare subscription."""

    subscription: PushSubscription

    @model_validator(mode="before")
    @classmethod
    def _unwrap(cls, data: Any) -> Any:
        if isinstance(data, dict) and "subscription" not in data and "endpoint" in data:
            return {"subscription": data}
        return data


class PushUnsubscribeRequest(_Req):
    endpoint: str = Field(min_length=1, max_length=2048)


# --------------------------------------------------------------- outcomes
class OutcomeRequest(_Req):
    signalId: str = Field(min_length=1, max_length=128)
    outcome: Literal["WIN", "LOSS", "BE"]
    pnlPct: Finite | None = None
    pnlR: Finite | None = None  # result in R multiples; feeds walk-forward when supplied

    @model_validator(mode="before")
    @classmethod
    def _normalise(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("outcome"), str):
            return {**data, "outcome": data["outcome"].strip().upper()}
        return data

    @model_validator(mode="after")
    def _result_matches_its_sign(self) -> OutcomeRequest:
        """A WIN cannot lose money and a LOSS cannot make it. Accepting a mislabelled
        outcome would feed the wrong sign into the daily/weekly loss limits (a LOSS
        with a positive pnl *raises* the running total and hides a real loss)."""
        for name in ("pnlPct", "pnlR"):
            value = getattr(self, name)
            if value is None:
                continue
            if self.outcome == "WIN" and value < 0:
                raise ValueError(f"{name} is negative ({value}) but the outcome is WIN")
            if self.outcome == "LOSS" and value > 0:
                raise ValueError(f"{name} is positive ({value}) but the outcome is LOSS")
        return self


# ---------------------------------------------------------------- MT5 EA
class EaBalanceRequest(_Req):
    balance: PositiveFinite
    equity: Finite | None = None
    margin: Finite | None = None
    freeMargin: Finite | None = None


class EaPricesRequest(_Req):
    """Rows are parsed one at a time by :func:`parse_ea_tick`, so a single bad row
    is skipped and counted instead of rejecting the whole batch."""

    prices: list[Any] = Field(min_length=1)


class EaTick(BaseModel):
    symbol: str
    price: float
    bid: float | None
    ask: float | None


def _pos_finite(x: Any) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float, str)):
        return None
    try:
        f = float(x)
    except ValueError:
        return None
    return f if math.isfinite(f) and f > 0 else None


def parse_ea_tick(row: Any) -> EaTick | None:
    """One EA row -> a tick, or None when it cannot be represented honestly.

    The EA sends ``{symbol, bid, ask, timestamp}``. The price is the bid/ask mid
    (the original Node contract); a bare ``bid`` is used when there is no ask; an
    explicit ``price`` wins when present. A crossed quote (ask < bid) is refused
    rather than averaged. The EA's ``timestamp`` is deliberately ignored: it is
    the send time, not the tick's market time, so it is no evidence of freshness.
    """
    if not isinstance(row, dict):
        return None
    sym = row.get("symbol")
    if not isinstance(sym, str):
        return None
    sym = sym.strip().upper()
    if not SYMBOL_RE.match(sym):
        return None
    bid, ask = _pos_finite(row.get("bid")), _pos_finite(row.get("ask"))
    if bid is not None and ask is not None and ask < bid:
        return None
    price = _pos_finite(row.get("price"))
    if price is None:
        if bid is None:
            return None
        price = (bid + ask) / 2.0 if ask is not None else bid
    return EaTick(symbol=sym, price=price, bid=bid, ask=ask)
