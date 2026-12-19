"""``/api/v1`` — the institutional, read-only, API-key-authenticated surface.

Every route here is protected by the router-level ``require_api_key``
dependency, and ``AuthService`` exempts ``/api/v1/`` from the dashboard auth
precisely because of that. ``tests/test_api_v1.py`` enumerates the router so a
route added without the dependency fails the build instead of shipping open.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from config import Settings
from contracts.api_v1 import (
    MarketResponse,
    QuoteStatus,
    SignalsResponse,
    StatusResponse,
    SymbolVerdict,
    VerdictsResponse,
)
from orchestrator.verdict import no_data_verdict
from services.apikeys import ApiKeyService, Verdict
from services.ratelimit import RateLimiter
from services.v1_mapper import map_quote, map_signal

log = logging.getLogger("omnicee.api.v1")

SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,24}$")


class V1Error(Exception):
    """Rendered by the app-level handler as ``{"error", "message", "requestId"}``."""

    def __init__(self, status: int, code: str, message: str,
                 headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


def _presented_key(request: Request) -> str | None:
    key = request.headers.get("x-api-key")
    if key:
        return key.strip()
    auth = request.headers.get("authorization") or ""
    return auth[7:].strip() if auth.lower().startswith("bearer ") else None


async def require_api_key(request: Request) -> str:
    """Authenticate the client, then apply that *client's* rate limit.

    The per-key limit lives here, not in the global middleware, on purpose: the
    middleware runs before the key is verified, and a bucket keyed on an
    unverified key id could be multiplied at will by inventing ids.
    """
    svc: ApiKeyService | None = getattr(request.app.state, "apikeys", None)
    if svc is None:
        raise V1Error(503, "service_starting", "api key service not ready")
    result = await asyncio.to_thread(svc.verify, _presented_key(request))
    if result.verdict is Verdict.UNAVAILABLE:
        raise V1Error(503, "key_store_unavailable",
                      "cannot verify API keys right now; retry shortly")
    if result.verdict is not Verdict.OK or result.key_id is None:
        raise V1Error(401, "invalid_api_key", "missing, malformed, unknown or revoked API key",
                      {"www-authenticate": "Bearer"})
    cfg: Settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.limiter
    if cfg.RATE_LIMIT_ENABLED:
        d = limiter.hit(f"client:{result.key_id}", cfg.RATE_LIMIT_CLIENT_PER_MIN)
        request.state.ratelimit = d
        if not d.allowed:
            retry = max(1, math.ceil(d.retry_after_s))
            if d.should_log:
                log.warning("api client rate limited",
                            extra={"key_id": result.key_id, "limit_per_min": d.limit})
            raise V1Error(429, "rate_limited", "rate limit exceeded",
                          {"retry-after": str(retry), "x-ratelimit-limit": str(d.limit),
                           "x-ratelimit-remaining": "0"})
    request.state.api_key_id = result.key_id
    return result.key_id


router = APIRouter(prefix="/api/v1", tags=["v1"], dependencies=[Depends(require_api_key)])

SymbolQ = Annotated[str | None, Query(pattern=SYMBOL_RE.pattern, description="e.g. EURUSD")]


@router.get("/signals", response_model=SignalsResponse, response_model_by_alias=True)
async def list_signals(
    request: Request,
    symbol: SymbolQ = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    since: Annotated[int | None, Query(ge=0, description="Only signals newer than this unix ms")] = None,
) -> SignalsResponse:
    """Newest-first actionable signals. Poll incrementally with ``since``."""
    db = request.app.state.db
    reachable, rows = await asyncio.to_thread(db.get_signals_checked, symbol, limit, since)
    now = int(time.time() * 1000)
    out = []
    dropped = 0
    for row in rows:
        sig = map_signal(row, now)
        if sig is None:
            dropped += 1
        else:
            out.append(sig)
    if dropped:
        log.warning("v1 signals: %d stored document(s) could not be represented", dropped)
    return SignalsResponse(generated_at=now, data_available=reachable,
                           count=len(out), signals=out)


@router.get("/market", response_model=MarketResponse, response_model_by_alias=True)
async def market(
    request: Request,
    symbols: Annotated[str | None, Query(description="Comma-separated; default = all configured")] = None,
) -> MarketResponse:
    """Latest quote per symbol with explicit freshness. A symbol with no data is
    listed as ``no_data`` rather than omitted, so absence is never ambiguous."""
    cfg: Settings = request.app.state.settings
    if symbols:
        wanted = [s.strip().upper() for s in symbols.split(",") if s.strip()]
        if not wanted or len(wanted) > 50 or not all(SYMBOL_RE.match(s) for s in wanted):
            raise V1Error(422, "invalid_symbols", "symbols must be 1-50 valid symbol names")
    else:
        wanted = list(cfg.symbols)
    fm = getattr(request.app.state, "feed_manager", None)
    rows: dict[str, Any] = fm.snapshot_rows() if fm else {}
    now = int(time.time() * 1000)
    quotes = [map_quote(s, rows.get(s), now, cfg.MAX_PRICE_AGE_MS) for s in wanted]
    count = {st: sum(1 for q in quotes if q.status is st) for st in QuoteStatus}
    return MarketResponse(
        generated_at=now, max_age_ms=cfg.MAX_PRICE_AGE_MS,
        live_count=count[QuoteStatus.LIVE], stale_count=count[QuoteStatus.STALE],
        no_data_count=count[QuoteStatus.NO_DATA], quotes=quotes)


@router.get("/status", response_model=StatusResponse, response_model_by_alias=True)
async def status(request: Request) -> StatusResponse:
    """Is the data behind the other two endpoints trustworthy right now?"""
    cfg: Settings = request.app.state.settings
    engine = getattr(request.app.state, "engine", None)
    fm = getattr(request.app.state, "feed_manager", None)
    now = int(time.time() * 1000)
    rows: dict[str, Any] = fm.snapshot_rows() if fm else {}
    quotes = [map_quote(s, rows.get(s), now, cfg.MAX_PRICE_AGE_MS) for s in cfg.symbols]
    live = sum(1 for q in quotes if q.status is QuoteStatus.LIVE)
    unexplained = sum(1 for q in quotes
                      if q.status is not QuoteStatus.LIVE and not q.closure_explains_age)
    reachable, _ = await asyncio.to_thread(request.app.state.db.get_signals_checked, None, 1, None)
    return StatusResponse(
        generated_at=now,
        engine_running=bool(engine._running) if engine is not None else None,
        signal_store_available=reachable,
        symbols_total=len(cfg.symbols), symbols_live=live,
        symbols_stale_unexplained=unexplained,
        max_price_age_ms=cfg.MAX_PRICE_AGE_MS)


@router.get("/verdicts", response_model=VerdictsResponse, response_model_by_alias=True)
async def verdicts(request: Request) -> VerdictsResponse:
    """The engine's latest answer for every configured symbol: a signal, a WAIT that says
    which way it leans and what is missing, or an explicit NO_DATA / ERROR. Never empty
    for a configured symbol. Use ``ageMs`` to judge freshness."""
    cfg: Settings = request.app.state.settings
    engine = getattr(request.app.state, "engine", None)
    now = int(time.time() * 1000)
    known: dict[str, Any] = dict(getattr(engine, "verdicts", {}) or {})
    out = []
    for sym in cfg.symbols:
        v = known.get(sym) or no_data_verdict(sym, "the engine has not analysed this symbol yet")
        at = v.get("at")
        out.append(SymbolVerdict(
            symbol=sym, status=v["status"], lean=v["lean"], lean_strength=v["leanStrength"],
            score=v.get("score"), score_needed=v.get("scoreNeeded"), score_gap=v.get("scoreGap"),
            agreement=v.get("agreement"), agreement_needed=v.get("agreementNeeded"),
            regime=v.get("regime"), missing=list(v.get("missing") or []), headline=v["headline"],
            at=at, age_ms=max(0, now - int(at)) if isinstance(at, int | float) else None))
    return VerdictsResponse(generated_at=now,
                            engine_running=bool(engine._running) if engine is not None else None,
                            count=len(out), verdicts=out)
