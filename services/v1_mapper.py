"""Map stored engine documents / live price rows onto the ``/api/v1`` contract.

Pure functions, no I/O. The stored documents come from several engine
generations, so everything is read defensively, but *defensively* never means
*inventing*: a field that is missing or unusable becomes ``None`` and, when it
matters, is named in ``dataQuality`` so the integrator can see it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from contracts.api_v1 import (
    AgentVoteV1,
    ConsensusV1,
    QuoteStatus,
    QuoteV1,
    Side,
    SignalV1,
    TargetV1,
)
from services.market_hours import closure_explains_age, is_open

_SIDES = {"LONG": Side.LONG, "BUY": Side.LONG, "SHORT": Side.SHORT, "SELL": Side.SHORT}
_DIRECTIONS = {"LONG", "SHORT", "FLAT"}
_FUTURE_TOLERANCE_MS = 60_000  # clock skew we forgive before flagging a signal as future-dated


def _num(x: Any, *, lo: float | None = None, hi: float | None = None) -> float | None:
    """A finite float within [lo, hi], else None. Booleans are not numbers."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    f = float(x)
    if not math.isfinite(f):
        return None
    if (lo is not None and f < lo) or (hi is not None and f > hi):
        return None
    return f


def _int(x: Any, *, lo: int = 0) -> int | None:
    n = _num(x)
    return int(n) if n is not None and n >= lo else None


def _ms(x: Any) -> int | None:
    """Unix milliseconds from an int/float or a datetime (stored in two forms)."""
    if isinstance(x, datetime):
        return int(x.timestamp() * 1000)
    n = _num(x, lo=0)
    return int(n) if n is not None else None


def _direction(x: Any) -> str | None:
    s = str(x).upper() if x is not None else ""
    return s if s in _DIRECTIONS else None


def _dict(x: Any) -> Mapping[str, Any]:
    return x if isinstance(x, Mapping) else {}


def _price(x: Any) -> float | None:
    """A level may be stored as a bare number or as {price|midPoint: n}."""
    if isinstance(x, Mapping):
        x = x.get("price", x.get("midPoint"))
    return _num(x, lo=0.0) if (_num(x) or 0) > 0 else None


def _levels_are_coherent(side: Side, entry: float, stop: float, targets: list[float]) -> bool:
    if not targets:
        return False
    if side is Side.LONG:
        return stop < entry and all(t > entry for t in targets)
    return stop > entry and all(t < entry for t in targets)


def map_signal(doc: Mapping[str, Any], now_ms: int) -> SignalV1 | None:
    """Convert one stored signal, or return None when it cannot be represented
    honestly (no id, symbol, direction or creation time)."""
    side = _SIDES.get(str(doc.get("action", "")).upper())
    sig_id = doc.get("id")
    symbol = doc.get("symbol")
    created = _ms(doc.get("timestamp"))
    if created is None:
        created = _ms(doc.get("createdAt"))
    if side is None or not isinstance(sig_id, str) or not sig_id \
            or not isinstance(symbol, str) or not symbol or created is None:
        return None

    issues: list[str] = []

    # ---- levels: never repaired, never guessed; incoherent ones are withheld
    entry = _price(doc.get("entry"))
    stop = _price(doc.get("stopLoss"))
    raw_targets = doc.get("targets")
    targets: list[TargetV1] = []
    for t in raw_targets if isinstance(raw_targets, list) else []:
        p = _price(t)
        if p is not None:
            td = _dict(t)
            targets.append(TargetV1(price=p, rr=_num(td.get("rr"), lo=0.0),
                                    close_pct=_num(td.get("closePct"), lo=0.0, hi=100.0)))
    risk_reward: float | None = None
    if entry is None or stop is None or not targets:
        issues.append("levels_missing")
        entry, stop, targets = None, None, []
    elif not _levels_are_coherent(side, entry, stop, [t.price for t in targets]):
        issues.append("levels_incoherent")
        entry, stop, targets = None, None, []
    else:
        risk = abs(entry - stop)
        if risk > 0:
            risk_reward = round(abs(targets[0].price - entry) / risk, 3)

    # ---- confidence: calibrated probability or nothing
    confidence = _num(doc.get("confidence"), lo=0.0, hi=1.0)
    if doc.get("confidence") is not None and confidence is None:
        issues.append("confidence_out_of_range")

    # ---- score / grade
    score_d = _dict(doc.get("score"))
    score = _num(score_d.get("final", doc.get("score")), lo=0.0, hi=100.0)
    grade = score_d.get("grade") if score_d.get("grade") in ("A", "B", "C", "D") else None

    # ---- consensus + votes
    cons_d = _dict(doc.get("consensus"))
    consensus = ConsensusV1(
        direction=_direction(cons_d.get("direction")),  # type: ignore[arg-type]
        raw_score=_num(cons_d.get("rawScore"), lo=-1.0, hi=1.0),
        agreement=_num(cons_d.get("agreement"), lo=0.0, hi=1.0),
        participating=_int(cons_d.get("participating")),
        failed=_int(cons_d.get("failed")),
    ) if cons_d else None
    raw_votes = doc.get("votes")
    votes = [
        AgentVoteV1(
            agent=str(v["agent"]),
            direction=_direction(v.get("direction")),  # type: ignore[arg-type]
            score=_num(v.get("score"), lo=-1.0, hi=1.0),
            weight=_num(v.get("weight"), lo=0.0),
            ok=v["ok"] if isinstance(v.get("ok"), bool) else None,
        )
        for v in (raw_votes if isinstance(raw_votes, list) else [])
        if isinstance(v, Mapping) and isinstance(v.get("agent"), str) and v["agent"]
    ]

    reasons = doc.get("reasons")
    rationale = [str(r) for r in reasons if isinstance(r, str)][:16] \
        if isinstance(reasons, list) else []

    if created > now_ms + _FUTURE_TOLERANCE_MS:
        issues.append("created_in_future")
    state = doc.get("state")
    regime = doc.get("regime")
    return SignalV1(
        id=sig_id,
        symbol=symbol.upper(),
        timeframe=doc.get("timeframe") if isinstance(doc.get("timeframe"), str) else None,
        side=side,
        state=state.lower() if isinstance(state, str) and state else None,
        grade=grade,
        score=score,
        confidence=confidence,
        confidence_basis="calibrated" if confidence is not None else "uncalibrated",
        regime=regime if isinstance(regime, str) else None,
        entry=entry,
        stop_loss=stop,
        targets=targets,
        risk_reward=risk_reward,
        consensus=consensus,
        votes=votes,
        rationale=rationale,
        created_at=created,
        age_ms=max(0, now_ms - created),
        data_quality=issues,
    )


def map_quote(symbol: str, row: Mapping[str, Any] | None, now_ms: int,
              max_age_ms: int) -> QuoteV1:
    """A quote is LIVE only if it has a valid price *and* a known, fresh arrival
    time. An unknown age is reported STALE, never LIVE."""
    price = _price(row.get("price")) if row is not None else None
    market_open = is_open(symbol, now_ms)
    if row is None or price is None:
        return QuoteV1(symbol=symbol, status=QuoteStatus.NO_DATA, market_open=market_open)
    received = _ms(row.get("atMs"))
    age = max(0, now_ms - received) if received is not None else None
    live = age is not None and age <= max_age_ms
    src = row.get("source")
    return QuoteV1(
        symbol=symbol,
        status=QuoteStatus.LIVE if live else QuoteStatus.STALE,
        market_open=market_open,
        closure_explains_age=(not live) and closure_explains_age(symbol, received, now_ms,
                                                                 max_age_ms),
        price=price,
        bid=_price(row.get("bid")),
        ask=_price(row.get("ask")),
        source=src if isinstance(src, str) else None,
        received_at=received,
        age_ms=age,
    )
