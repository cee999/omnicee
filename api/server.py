"""Public API surface + Socket.IO bridge + feed lifecycle.

Replaces the Node `api/server.js`, `api/realtime.js` and `webapp/ws-server.js`
in one place. Route paths, query params and payload shapes mirror the Node
contract so `webapp-react` keeps working unchanged:

  GET  /api/market            resolved price rows
  GET  /api/candles           OHLC per symbol/timeframe
  GET  /api/health            engine + feed + mongo health
  GET  /api/signals           recent signals
  GET  /api/calendar          upcoming economic events
  GET  /api/news              scored headlines
  GET  /api/audit-trail       engine decisions incl. waits
  GET  /api/status            orchestrator status
  GET  /api/learning          pattern performance profiles
  GET  /api/equity-curve      balance curve from outcomes
  GET  /api/heatmap           multi-timeframe change map
  GET  /api/hurst             chaos read per symbol
  GET  /api/levels            S/R pivot levels
  GET  /api/outlook           market outlook brief
  GET  /api/sentiment         fear&greed + crypto global + cot
  GET  /api/feed-health       per-feed connection matrix
  GET  /api/cache/status      warm/cold cache state
  GET  /api/api-vault         researched provider catalog
  POST /api/auth/email/request    request OTP
  POST /api/auth/email/verify     verify OTP -> session token
  POST /api/auth/email/logout     drop session
  GET  /api/auth/me               session identity
  POST /api/alerts/test       fire a test web-push alert

Socket.IO events out: market_update, signal, engine_telemetry, feed_health.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Annotated, Any

import socketio
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from analytics.market_map import build_market_map
from config import get_settings
from contracts.api_requests import (
    MAX_EA_TICKS,
    EaBalanceRequest,
    EaPricesRequest,
    EmailRequest,
    EmailVerify,
    LogoutRequest,
    OutcomeRequest,
    PushSubscribeRequest,
    PushUnsubscribeRequest,
    parse_ea_tick,
)
from feeds.api_vault import status_report as vault_report
from feeds.base import supervise
from feeds.cot import CotFeed, CotReport
from feeds.history import HistoryBackfill
from feeds.integrity import DataIntegrityMonitor
from feeds.manager import FeedManager
from feeds.myfxbook import MyfxbookFeed
from feeds.news import fetch_news
from feeds.newsdesk import DEFAULT_SOURCES, NewsDesk, extra_sources, finnhub_sources, wire_sources
from feeds.newswire import fetch_wire
from feeds.premium_feeds import KrakenFeed, StockDataPoller, TwelveDataPoller
from feeds.rest_pollers import (
    AlphaVantageSentiment,
    BiQuotePoller,
    CalendarPoller,
    ExchangeRatePoller,
    FrankfurterPoller,
    MarketInfoPoller,
    TradingViewPoller,
    YahooQuotePoller,
)
from feeds.ws_feeds import BinanceFeed, DerivFeed, FinnhubWS
from intel.service import IntelService
from orchestrator.engine import Orchestrator
from scanner.service import ChartScanner
from services.auth import AuthBackendUnavailable, timing_safe_eq

log = logging.getLogger("omnicee.api.server")

def _socket_origins() -> list[str] | None:
    """Same-origin only unless CORS_ORIGIN lists explicit origins. Never '*'."""
    raw = get_settings().CORS_ORIGIN
    origins = [o.strip() for o in raw.split(",") if o.strip() and o.strip() != "*"]
    return origins or None


sio = socketio.AsyncServer(async_mode="asgi", cors_allowed_origins=_socket_origins())

router = APIRouter(prefix="/api")


def _cfg(request: Request):
    return request.app.state.settings


def _engine(request: Request) -> Orchestrator | None:
    return getattr(request.app.state, "engine", None)


def _fm(request: Request) -> FeedManager | None:
    return getattr(request.app.state, "feed_manager", None)


def _db(request: Request):
    return getattr(request.app.state, "db", None)


# --------------------------------------------------------------------- market
@router.get("/market")
async def market(request: Request, symbols: str | None = None) -> dict[str, Any]:
    fm = _fm(request)
    if fm is None:
        raise HTTPException(503, "engine disabled")
    want = [s.strip().upper() for s in symbols.split(",")] if symbols else None
    rows = fm.resolved_market_rows(want)
    return {"ok": bool(rows), "market": rows, "rows": rows, "count": len(rows), "timestamp": int(time.time() * 1000),
            "note": None if rows else "no live prices yet — feeds warming up"}


@router.get("/scanner")
async def scanner_all(request: Request) -> dict[str, Any]:
    """Live chart-scanner output: ranked opportunities plus a compact read of every chart."""
    sc = getattr(request.app.state, "scanner", None)
    if sc is None:
        return {"ok": True, "enabled": False, "opportunities": [], "reads": {}}
    return {**sc.snapshot(), "enabled": True}


@router.get("/day-outlook")
async def day_outlook(request: Request) -> dict[str, Any]:
    """What to expect today for each market: daily lean (with its tested record), levels, sessions, news."""
    sc = getattr(request.app.state, "scanner", None)
    return {"ok": True, "markets": sc.day_outlook() if sc else []}


@router.get("/intel")
async def intel(request: Request) -> dict[str, Any]:
    """Cross-market intelligence: sessions, currency strength, risk regime, movers, volatility, correlations."""
    svc = getattr(request.app.state, "intel", None)
    if svc is None:
        return {"ok": True, "enabled": False}
    return {**await asyncio.to_thread(svc.snapshot), "enabled": True}


@router.get("/scanner/{symbol}")
async def scanner_symbol(request: Request, symbol: str, timeframe: str = "H1") -> dict[str, Any]:
    """Full read of one chart: levels, reaction odds, forecast band and its open setups."""
    sc = getattr(request.app.state, "scanner", None)
    out = sc.detail(symbol.upper(), timeframe) if sc else None
    if out is None:
        raise HTTPException(404, "no scan yet for this symbol/timeframe")
    return out


@router.get("/edge")
async def edge(request: Request) -> dict[str, Any]:
    """Setup-by-market evidence with false-discovery control: what actually looks like an edge."""
    sc = getattr(request.app.state, "scanner", None)
    if sc is None:
        return {"ok": True, "enabled": False, "cells": [], "pooled": []}
    return {**await asyncio.to_thread(sc.edge), "enabled": True}


_MAP_TTL_S = 30.0


@router.get("/market-map")
async def market_map(request: Request) -> dict[str, Any]:
    """Correlation, dollar strength and market temperature from the hourly history we already hold."""
    fm = _fm(request)
    if fm is None:
        raise HTTPException(503, "engine disabled")
    state = request.app.state
    hit = getattr(state, "_market_map_cache", None)
    if hit and time.monotonic() - hit[0] < _MAP_TTL_S:
        return hit[1]
    syms = _cfg(request).symbols
    h1 = {s: fm.store.get(s, "H1") for s in syms}
    out = await asyncio.to_thread(build_market_map, h1, syms)
    out["asOf"] = int(time.time() * 1000)
    state._market_map_cache = (time.monotonic(), out)
    return out


@router.get("/history-status")
async def history_status(request: Request) -> dict[str, Any]:
    """What data the models stand on: bars per symbol/timeframe and which provider filled them."""
    h = getattr(request.app.state, "history", None)
    return {"enabled": h is not None, "coverage": h.coverage if h else {},
            "timeframes": h.timeframes if h else [], "symbols": h.symbols if h else []}


@router.get("/candles")
async def candles(request: Request, symbol: str, timeframe: str = "M15", limit: int = 300) -> dict[str, Any]:
    fm = _fm(request)
    if fm is None:
        raise HTTPException(503, "engine disabled")
    rows = fm.store.get(symbol.upper(), timeframe.upper())[-min(limit, 600):]
    return {"ok": bool(rows), "symbol": symbol.upper(), "timeframe": timeframe.upper(),
            "candles": rows, "count": len(rows)}


@router.get("/heatmap")
async def heatmap(request: Request) -> dict[str, Any]:
    fm = _fm(request)
    if fm is None:
        raise HTTPException(503, "engine disabled")
    out = []
    for sym in _cfg(request).symbols:
        row = {"symbol": sym}
        for tf in _cfg(request).timeframes:
            arr = fm.store.get(sym, tf)
            if len(arr) >= 2:
                prev, last = float(arr[-2]["close"]), float(arr[-1]["close"])
                row[tf] = round((last - prev) / prev * 100, 3) if prev else None
            else:
                row[tf] = None
        out.append(row)
    return {"ok": True, "tiles": out, "rows": out, "timeframes": _cfg(request).timeframes}


@router.get("/levels")
async def levels(request: Request, symbol: str | None = None) -> dict[str, Any]:
    fm = _fm(request)
    if fm is None:
        raise HTTPException(503, "engine disabled")

    def _calc(sym: str) -> list[dict[str, Any]] | None:
        arr = fm.store.get(sym, "D1") or fm.store.get(sym, "H4")
        if len(arr) < 10:
            return None
        high = max(float(c["high"]) for c in arr[-30:])
        low = min(float(c["low"]) for c in arr[-30:])
        close = float(arr[-1]["close"])
        rng = max(high - low, 1e-12)
        piv = (high + low + close) / 3
        return [
            {"name": "R3", "price": round(high + 2 * (piv - low), 6)},
            {"name": "R2", "price": round(piv + rng / 2, 6)},
            {"name": "R1", "price": round(2 * piv - low, 6)},
            {"name": "PP", "price": round(piv, 6)},
            {"name": "S1", "price": round(2 * piv - high, 6)},
            {"name": "S2", "price": round(piv - rng / 2, 6)},
            {"name": "S3", "price": round(low - 2 * (high - piv), 6)},
        ]

    if symbol:
        sym = symbol.upper()
        ls = _calc(sym)
        return {"ok": ls is not None, "symbol": sym, "levels": ls or [],
                "note": None if ls else "insufficient candles"}
    # No symbol → full map for the desk (frontend polls it without args).
    return {"ok": True, "levels": {s: _calc(s) for s in _cfg(request).symbols}}


# -------------------------------------------------------------------- engine
_BOOT_MS = int(time.time() * 1000)


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    engine = _engine(request)
    db = _db(request)
    fm = _fm(request)
    feed_health = await fm.health_report() if fm else {"ok": None, "feeds": [], "summary": {}}
    return {
        "status": "ok" if (engine and engine._running) else "degraded",
        "service": "omnicee-python-backend",
        "engine": engine.status() if engine else {"running": False, "reason": "DISABLE_ENGINE=1"},
        "mongo": await asyncio.to_thread(db.health) if db else {"ok": None, "enabled": False},
        "feeds": feed_health["feeds"],
        "summary": feed_health["summary"],
        "uptime": round((int(time.time() * 1000) - _BOOT_MS) / 1000),
        "eaAuthFailures": None,
        "eaAuthLastFailureAt": None,
        "timestamp": int(time.time() * 1000),
    }


@router.get("/signals")
async def signals(request: Request, symbol: str | None = None, limit: int = 100) -> dict[str, Any]:
    db = _db(request)
    rows = await asyncio.to_thread(db.get_signals, symbol, limit) if db else []
    source = "database"
    engine = _engine(request)
    if not rows and engine is not None:
        # No database (or it is unreachable): signals that did fire must still be visible.
        wanted = symbol.upper() if symbol else None
        kept = [s for s in list(getattr(engine, "recent_signals", ()))
                if wanted is None or s.get("symbol") == wanted]
        rows = kept[:max(1, min(200, limit))]
        if rows:
            source = "memory"
    return {"ok": True, "signals": rows, "count": len(rows), "source": source,
            "note": None if rows else "no signals yet — gates may be holding"}


@router.get("/audit-trail")
async def audit_trail(request: Request, limit: int = 100) -> dict[str, Any]:
    engine = _engine(request)
    rows = engine.audit.tail(min(limit, 500)) if engine else []
    near = [e for e in rows if str(e.get("action", "")).upper() in ("WAIT", "NEAR_MISS")]
    return {"ok": True, "entries": rows, "nearMisses": near, "count": len(rows)}


@router.get("/status")
async def status(request: Request) -> dict[str, Any]:
    engine = _engine(request)
    return {"ok": True, "orchestrator": engine.status() if engine else None}


@router.get("/learning")
async def learning(request: Request) -> dict[str, Any]:
    db = _db(request)
    profiles = await asyncio.to_thread(db.get_learning_profiles) if db else []
    return {"ok": True, "profiles": profiles, "count": len(profiles)}


@router.get("/equity-curve")
async def equity_curve(request: Request) -> dict[str, Any]:
    db = _db(request)
    curve = await asyncio.to_thread(db.get_equity_curve) if db else []
    return {"ok": True, "curve": curve, "count": len(curve)}


@router.get("/hurst")
async def hurst(request: Request) -> dict[str, Any]:
    import numpy as np

    from features.indicators import hurst as hurst_fn
    fm = _fm(request)
    if fm is None:
        raise HTTPException(503, "engine disabled")
    rows = []
    for sym in _cfg(request).symbols:
        arr = fm.store.get(sym, "H4") or fm.store.get(sym, "M15")
        if len(arr) < 100:
            rows.append({"symbol": sym, "hurst": None, "note": "insufficient candles"})
            continue
        closes = np.asarray([c["close"] for c in arr], dtype=float)
        h = hurst_fn(closes)
        rows.append({"symbol": sym, "hurst": round(float(h), 4),
                     "character": "trending" if h > 0.55 else "mean-reverting" if h < 0.45 else "random-walk"})
    return {"ok": True, "board": rows, "rows": rows}


# ------------------------------------------------------------------- content
@router.get("/calendar")
async def calendar(request: Request, limit: int = 50) -> dict[str, Any]:
    cal = getattr(request.app.state, "calendar", None)
    events = cal.upcoming(limit) if cal else []
    return {"ok": True, "events": events, "count": len(events),
            "note": None if events else "calendar sources warming up"}


@router.get("/news/desk")
async def news_desk(request: Request, limit: int = 60, category: str | None = None, asset: str | None = None,
                    impact: str | None = None, hours: float = 24, sort: str = "rank", q: str | None = None) -> dict[str, Any]:
    """Everything the News tab shows in one round trip: ranked stories, per-market pulse, breaking list,
    source health, the next economic events and the crypto fear/greed + dominance snapshot."""
    desk = getattr(request.app.state, "newsdesk", None)
    if desk is None:
        return {"ok": True, "enabled": False, "stories": [], "count": 0}
    cal = getattr(request.app.state, "calendar", None)
    mi = getattr(request.app.state, "market_info", None)
    now_ms = int(time.time() * 1000)
    stories = desk.stories(limit=limit, category=category, asset=asset, impact=impact, hours=max(0.25, min(72.0, hours)),
                           sort="latest" if sort == "latest" else "rank", q=q)
    events = [e for e in (cal.upcoming(60) if cal else []) if e.get("impact") in ("high", "medium")
              and now_ms - 3 * 3600_000 <= e["time"] <= now_ms + 72 * 3600_000]
    events.sort(key=lambda e: e["time"])
    return {"ok": True, "enabled": True, "now": now_ms, "stories": stories, "count": len(stories),
            "pulse": desk.pulse(), "breaking": desk.breaking(), "status": desk.status(), "calendar": events[:25],
            "crypto": {"fearGreed": mi.fear_greed if mi else None, "global": mi.crypto_global if mi else None}}


@router.get("/news")
async def news(symbol: str | None = None, limit: int = 60) -> dict[str, Any]:
    """Live wire first (many sources, tagged, newest first). Yahoo search fills in only if the wire is empty."""
    limit = max(1, min(limit, 120))
    wire: dict[str, Any] = {}
    try:
        wire = await fetch_wire()
    except Exception:
        log.exception("news wire failed")
    items = list(wire.get("items") or [])
    if symbol:
        want = symbol.upper()
        items = [i for i in items if want in (i.get("markets") or [])]
    if not items:
        try:
            items = await fetch_news(limit=limit, symbol=symbol)
        except Exception:
            log.exception("news fetch failed")
            items = []
    return {"ok": True, "news": items[:limit], "count": len(items[:limit]), "asOf": wire.get("asOf"),
            "sources": wire.get("sources") or {}, "liveSources": wire.get("liveSources", 0),
            "totalSources": wire.get("totalSources", 0), "stale": bool(wire.get("stale"))}


@router.get("/sentiment")
async def sentiment(request: Request) -> dict[str, Any]:
    mi = getattr(request.app.state, "market_info", None)
    cot = getattr(request.app.state, "cot_feed", None)
    myfxbook = getattr(request.app.state, "myfxbook_feed", None)
    return {"ok": True,
            "fearGreed": mi.fear_greed if mi else None,
            "cryptoGlobal": mi.crypto_global if mi else None,
            "cot": {sym: cot.parser.analyze(sym) for sym in (_cfg(request).symbols[:4])} if cot else {},
            "myfxbook": myfxbook.snapshot() if myfxbook and myfxbook.enabled else None}


@router.get("/outlook")
async def outlook(request: Request) -> dict[str, Any]:
    engine = _engine(request)
    fm = _fm(request)
    ranked = engine.ranker.get_ranked(10) if engine else []
    rows = fm.resolved_market_rows() if fm else []
    bull = [r for r in ranked if r.get("action") in ("LONG", "BUY")]
    bear = [r for r in ranked if r.get("action") in ("SHORT", "SELL")]
    return {"ok": True, "topOpportunities": ranked[:5],
            "bias": "RISK-ON" if len(bull) > len(bear) else "RISK-OFF" if len(bear) > len(bull) else "MIXED",
            "pricesTracked": len(rows),
            "outlook": {"topOpportunities": ranked[:5],
                        "bias": "RISK-ON" if len(bull) > len(bear) else "RISK-OFF" if len(bear) > len(bull) else "MIXED",
                        "pricesTracked": len(rows)}}


# -------------------------------------------------------------------- feeds
@router.get("/feed-health")
async def feed_health(request: Request) -> dict[str, Any]:
    fm = _fm(request)
    report = await fm.health_report() if fm else {"ok": None, "feeds": [], "summary": {}}
    return {"ok": True, **report}


@router.get("/cache/status")
async def cache_status(request: Request) -> dict[str, Any]:
    fm = _fm(request)
    import os
    files = {}
    for name in ("market.json", "candles.json"):
        path = f".cache/{name}"
        if os.path.exists(path):
            st = os.stat(path)
            files[name] = {"sizeBytes": st.st_size, "modifiedAt": int(st.st_mtime * 1000)}
        else:
            files[name] = None
    candle_count = sum(len(tfs) for tfs in (fm.store.all().values() if fm else []))
    return {"ok": True, "files": files, "candleSeries": candle_count,
            "warm": candle_count > 0}


@router.get("/api-vault")
async def api_vault() -> dict[str, Any]:
    return {"ok": True, **vault_report()}


# --------------------------------------------------------------------- auth
# Single mechanism for the web login: email OTP. No desk password — that was
# a second, half-wired gate (frontend copy literally called it "optional if
# not required") layered on top of the thing that actually authenticates.
# One canonical path per action; the old bare /auth/email, /auth/verify and
# /auth/logout aliases were unused (webapp-react has only ever called the
# /auth/email/* forms) and /auth/email/logout — the one path the frontend
# actually calls — was never registered, so logout has been silently 404ing.
def _auth_failure(out: dict[str, Any]) -> JSONResponse:
    """Service-level auth failure as ``{ok: false, error}`` -- the shape the
    dashboard reads (``data.error``). ``HTTPException`` would send ``{detail}``,
    which the login screen cannot show."""
    return JSONResponse({k: v for k, v in out.items() if k != "status"},
                        status_code=int(out["status"]))


def _session_token(request: Request) -> str:
    """The caller's session token from ``x-session-token`` or a Bearer header."""
    token = request.headers.get("x-session-token") or ""
    if not token:
        bearer = request.headers.get("authorization") or ""
        token = bearer[7:].strip() if bearer.lower().startswith("bearer ") else ""
    return token


@router.post("/auth/email/request", response_model=None)
async def auth_email_request(request: Request, body: EmailRequest) -> dict[str, Any] | JSONResponse:
    auth = getattr(request.app.state, "auth", None)
    if auth is None:
        raise HTTPException(503, "auth not configured")
    cfg = _cfg(request)
    out = await asyncio.to_thread(  # Brevo HTTP call: up to 10s, must not stall the loop
        auth.request_otp, body.email, getattr(request.state, "client_ip", "unknown"))
    if out.get("status"):
        return _auth_failure(out)
    if out.get("devCode") and cfg.NODE_ENV == "production" and not cfg.ALLOW_DEV_OTP:
        out.pop("devCode", None)
    return out


@router.post("/auth/email/verify", response_model=None)
async def auth_email_verify(request: Request, body: EmailVerify) -> dict[str, Any] | JSONResponse:
    auth = getattr(request.app.state, "auth", None)
    if auth is None:
        raise HTTPException(503, "auth not configured")
    out = await asyncio.to_thread(auth.verify_otp, body.email, body.code)
    if out.get("status"):
        return _auth_failure(out)
    return out


@router.post("/auth/email/logout")
async def auth_email_logout(request: Request, body: LogoutRequest | None = None) -> dict[str, Any]:
    """Revoke the caller's session. The dashboard sends the token in a header and
    no body; a body token is also honoured."""
    auth = getattr(request.app.state, "auth", None)
    token = (body.token if body else None) or _session_token(request)
    if auth and token:
        await asyncio.to_thread(auth.logout, token)
    return {"ok": True}


@router.get("/auth/me", response_model=None)
async def auth_me(request: Request, token: str | None = None) -> dict[str, Any] | JSONResponse:
    auth = getattr(request.app.state, "auth", None)
    if auth is None:
        return {"ok": False, "email": None}
    try:
        email = await asyncio.to_thread(auth.session_email, token)
    except AuthBackendUnavailable:
        return JSONResponse({"ok": False, "email": None, "error": "auth backend unavailable",
                             "retryable": True}, status_code=503)
    return {"ok": bool(email), "email": email}


# -------------------------------------------------------------------- alerts
def _require_admin(request: Request) -> None:
    """Sign-up is open, so actions that change what every user sees need the owner: the app
    token, or a session whose email is in ADMIN_EMAILS. In production an empty list admits no session."""
    cfg, auth = _cfg(request), getattr(request.app.state, "auth", None)
    if auth is not None and auth.check_app_token(request.headers.get("x-app-token")):
        return
    admins = {e.strip().lower() for e in cfg.ADMIN_EMAILS.split(",") if e.strip()}
    if not admins and cfg.NODE_ENV != "production":
        return
    email = auth.session_email(_session_token(request)) if auth else None
    if not email or email.lower() not in admins:
        raise HTTPException(403, "only the app owner can do this")


@router.post("/alerts/test", dependencies=[Depends(_require_admin)])
async def alerts_test(request: Request) -> dict[str, Any]:
    alerts = getattr(request.app.state, "alerts", None) if _engine(request) else None
    if alerts is None:
        raise HTTPException(503, "engine disabled")
    result = await alerts.send_web_push({"body": "OMNICEE test alert — backend live", "url": "/"})
    return {"ok": True, "webPush": result}


@router.get("/push/public-key")
async def push_public_key(request: Request) -> dict[str, Any]:
    key = _cfg(request).WEB_PUSH_PUBLIC_KEY
    if not key:
        raise HTTPException(503, "web push not configured")
    return {"publicKey": key}


def _push_user(request: Request) -> str:
    """Stable id for the caller: session email when present, else 'shared'."""
    auth = getattr(request.app.state, "auth", None)
    token = _session_token(request)
    email = auth.session_email(token) if (auth and token) else None
    return email or "shared"


@router.post("/push/subscribe")
async def push_subscribe(request: Request, body: PushSubscribeRequest) -> dict[str, Any]:
    db = _db(request)
    if db is None:
        raise HTTPException(503, "persistence disabled")
    user = await asyncio.to_thread(_push_user, request)
    await asyncio.to_thread(db.save_push_subscription, user,
                            body.subscription.model_dump(exclude_none=True))
    return {"ok": True}


@router.post("/push/unsubscribe")
async def push_unsubscribe(request: Request, body: PushUnsubscribeRequest) -> dict[str, Any]:
    db = _db(request)
    if db is None:
        raise HTTPException(503, "persistence disabled")
    user = await asyncio.to_thread(_push_user, request)
    await asyncio.to_thread(db.remove_push_subscription, user, body.endpoint)
    return {"ok": True}


# ------------------------------------------------- frontend-only endpoints
@router.get("/watchlist")
async def watchlist(request: Request) -> dict[str, Any]:
    """Opportunity ranking + real relative strength from live candle closes."""
    engine = _engine(request)
    fm = _fm(request)
    ranked = engine.ranker.get_ranked(10) if engine else []
    rs: list[dict[str, Any]] = []
    if fm:
        for sym in _cfg(request).symbols:
            arr = fm.store.get(sym, "H1") or fm.store.get(sym, "M15")
            if len(arr) >= 2:
                prev, last = float(arr[-2]["close"]), float(arr[-1]["close"])
                if prev:
                    rs.append({"symbol": sym, "change": round((last - prev) / prev * 100, 3)})
    rs.sort(key=lambda r: r["change"], reverse=True)
    return {"ok": True, "opportunities": ranked, "relativeStrength": rs or None,
            "note": None if (rs or ranked) else "insufficient data for watchlist scoring"}


@router.get("/journal")
async def journal(request: Request, limit: int = 500) -> dict[str, Any]:
    """Aggregate trading-journal stats from recorded outcomes (real only)."""
    db = _db(request)
    rows = await asyncio.to_thread(db.get_outcomes, limit) if db else []
    wins = sum(1 for r in rows if r.get("outcome") == "WIN")
    losses = sum(1 for r in rows if r.get("outcome") == "LOSS")
    breaks = sum(1 for r in rows if r.get("outcome") == "BE")
    total = len(rows)
    return {"ok": True, "count": total,
            "stats": {"total": total, "wins": wins, "losses": losses, "breakEven": breaks,
                      "winRate": round(wins / total, 4) if total else None}}


@router.get("/desk-brief")
async def desk_brief(request: Request) -> dict[str, Any]:
    """Session briefing composed from real engine/calendar state only."""
    engine = _engine(request)
    fm = _fm(request)
    cal = getattr(request.app.state, "calendar", None)
    ranked = engine.ranker.get_ranked(5) if engine else []
    events = cal.upcoming(3) if cal else []
    utc_h = time.gmtime().tm_hour
    if utc_h < 8:
        session = "Sydney / Tokyo"
    elif utc_h < 13:
        session = "London"
    elif utc_h < 16:
        session = "London / New York overlap"
    elif utc_h < 21:
        session = "New York"
    else:
        session = "Late New York / Sydney"
    rows = fm.resolved_market_rows() if fm else []
    return {"ok": True, "session": session, "utcHour": utc_h,
            "topOpportunities": ranked, "nextEvents": events,
            "pricesTracked": len(rows),
            "chartOpportunities": [
                {k: o[k] for k in ("headline", "symbol", "timeframe", "direction", "grade", "quality",
                                   "entry", "stop", "target1", "verdict")}
                for o in (getattr(getattr(request.app.state, "scanner", None), "opps", None) or [])[:5]],
            "note": None if (ranked or events) else "engine warming up — brief fills in as feeds connect"}


@router.get("/engine")
async def engine_status(request: Request) -> dict[str, Any]:
    engine = _engine(request)
    if engine is None:
        return {"ok": False, "running": False, "reason": "DISABLE_ENGINE=1"}
    return {"ok": True, **engine.status()}


@router.get("/verdicts")
async def verdicts(request: Request) -> dict[str, Any]:
    """Latest one-line answer per symbol (signal / WAIT with lean and what is missing / no data / error)."""
    engine = _engine(request)
    if engine is None:
        return {"ok": False, "verdicts": {}, "reason": "DISABLE_ENGINE=1"}
    return {"ok": True, "verdicts": dict(engine.verdicts)}


@router.get("/stats")
async def stats(request: Request) -> dict[str, Any]:
    db = _db(request)
    counts = await asyncio.to_thread(db.get_stats) if db else {}
    engine = _engine(request)
    acct = engine.account_state if engine else None
    return {"ok": True, "stats": counts, "db": counts,
            "engine": engine._last_cycle_stats if engine else {},
            # Real MT5-reported balance only — null until the EA syncs,
            # never a fabricated number.
            "accountBalance": acct.get("balance") if acct else None,
            "accountEquity": acct.get("equity") if acct else None}


@router.get("/outcomes")
async def outcomes(request: Request, limit: int = 200) -> dict[str, Any]:
    db = _db(request)
    rows = await asyncio.to_thread(db.get_outcomes, limit) if db else []
    return {"ok": True, "outcomes": rows, "count": len(rows)}


@router.post("/outcomes", dependencies=[Depends(_require_admin)])
async def record_outcome(request: Request, body: OutcomeRequest) -> dict[str, Any]:
    """Record a closed trade exactly once.

    The first report for a ``signalId`` wins. A repeat of the same outcome is
    acknowledged (``duplicate: true``) without touching the circuit breaker, so a
    client retry cannot double-count a loss. A *different* outcome for an already
    recorded signal is a 409: recorded results are never rewritten, because the
    breaker and the calibrator have already used them.
    """
    db = _db(request)
    if db is None:
        raise HTTPException(503, "persistence disabled")
    record: dict[str, Any] = {"signalId": body.signalId, "outcome": body.outcome}
    # Optional figures are stored only when the caller supplied them.
    for key in ("pnlPct", "pnlR"):
        if getattr(body, key) is not None:
            record[key] = getattr(body, key)
    # Copy what the learners need from the signal itself; an unknown or expired
    # signal is still recorded, it just cannot be used for calibration.
    signal = await asyncio.to_thread(db.get_signal, body.signalId)
    if signal is not None:
        record["symbol"] = signal.get("symbol")
        record["rawScore"] = (signal.get("consensus") or {}).get("rawScore")
    doc, created = await asyncio.to_thread(db.save_outcome, record)
    if doc is None:
        return {"ok": False, "outcome": None}
    if not created:
        if doc.get("outcome") != body.outcome:
            raise HTTPException(
                409, f"outcome for {body.signalId} is already recorded as {doc.get('outcome')}")
        return {"ok": True, "outcome": doc, "duplicate": True}
    engine = _engine(request)
    if engine is not None:
        # pnlPct is optional; when absent only the streak/trade count move.
        await asyncio.to_thread(engine.record_outcome, body.outcome, body.pnlPct or 0.0)
    response: dict[str, Any] = {"ok": True, "outcome": doc}
    if body.outcome != "BE" and body.pnlPct is None:
        # Not an error (older clients send just the result) but it must not be silent:
        # without pnlPct the trade moves the streak and trade count, not the loss limits.
        log.warning("outcome %s recorded without pnlPct: daily/weekly loss limits not updated", body.signalId)
        response["warning"] = "pnlPct not supplied: the daily and weekly loss limits were not updated"
    return response


# -------------------------------------------------------- MT5 EA bridge
def _require_ea_secret(request: Request,
                       x_ea_secret: Annotated[str | None, Header()] = None) -> None:
    """Route dependency: runs before the body is validated, so an unauthenticated
    caller gets 401 and never learns anything about the payload shape."""
    expected = _cfg(request).EA_SECRET
    if not expected:
        raise HTTPException(503, "EA_SECRET not configured")
    if not x_ea_secret or not timing_safe_eq(x_ea_secret, expected):
        raise HTTPException(401, "invalid EA secret")


@router.post("/ea/balance", dependencies=[Depends(_require_ea_secret)])
async def ea_balance(request: Request, body: EaBalanceRequest) -> dict[str, Any]:
    """MT5 EA account sync — gates and sizing run on the real balance."""
    engine = _engine(request)
    if engine is None:
        raise HTTPException(503, "engine disabled")
    await asyncio.to_thread(engine.sync_balance, body.balance)
    # Unreported figures stay None; nothing is defaulted to 0.
    engine.account_state = {
        "balance": body.balance, "equity": body.equity,
        "margin": body.margin, "freeMargin": body.freeMargin,
        "atMs": int(time.time() * 1000),
    }
    await engine.bus.emit("balance", {"balance": body.balance, "equity": body.equity,
                                      "source": "mt5_ea", "at": engine.account_state["atMs"]})
    return {"ok": True, "balance": body.balance}


@router.get("/ea/signals", dependencies=[Depends(_require_ea_secret)])
async def ea_signals(request: Request) -> dict[str, Any]:
    """Latest executable signals for the MT5 EA poller."""
    db = _db(request)
    rows = await asyncio.to_thread(db.get_signals, limit=20) if db else []
    now = time.time() * 1000
    # Only calibrated-confidence signals are executable: CANDIDATE means
    # confidence was never earned, and the EA must not trade on it.
    executable = {"validated", "approved"}
    fresh = [r for r in rows
             if now - float(r.get("timestamp") or 0) < 10 * 60_000
             and str(r.get("state") or "") in executable]
    return {"ok": True, "signals": fresh[:5],
            "note": None if fresh else "no validated signals in the last 10 minutes"}


@router.post("/ea/prices", dependencies=[Depends(_require_ea_secret)])
async def ea_prices(request: Request, body: EaPricesRequest) -> dict[str, Any]:
    """Broker tick push from the MT5 EA (source rank 100 — beats every feed).

    ``accepted`` = handed to the quote-integrity guard, which may still reject a
    tick (see ``/api/health`` -> ``quoteGuard``). ``rejected`` = rows that could not
    be read as a tick or name a symbol this deployment does not track.
    """
    fm = _fm(request)
    if fm is None:
        raise HTTPException(503, "engine disabled")
    tracked = {sym.upper() for sym in _cfg(request).symbols}
    rows = body.prices[:MAX_EA_TICKS]
    accepted = 0
    untracked: set[str] = set()
    for row in rows:
        tick = parse_ea_tick(row)
        if tick is None:
            continue
        if tick.symbol not in tracked:
            untracked.add(tick.symbol)
            continue
        await fm.on_price(tick.symbol, tick.price, "mt5_ea", bid=tick.bid, ask=tick.ask)
        accepted += 1
    return {"ok": True, "accepted": accepted, "rejected": len(rows) - accepted,
            "ignored": len(body.prices) - len(rows), "untrackedSymbols": sorted(untracked)[:10]}


# ------------------------------------------------------------ socket bridge
# The React app listens on these names (the Node contract); the bus emits the
# engine's internal names. Map at the boundary, never inside the engine.
CHANNEL_ALIAS = {"market_update": "market", "engine_telemetry": "telemetry"}


async def _socket_bridge(app) -> None:
    """Fan the event bus out to connected Socket.IO clients."""
    bus = app.state.bus
    q = bus.subscribe_queue("market_update", "signal", "engine_telemetry",
                            "feed_health", "candles_seeded", "scanner_update", "news_update")
    while True:
        channel, payload = await q.get()
        try:
            await sio.emit(CHANNEL_ALIAS.get(channel, channel), payload)
        except Exception:
            log.exception("socket emit failed for %s", channel)


# ---- Socket.IO client contract (subscribe / history / heartbeat) ---------
@sio.event
async def connect(sid: str, environ: dict[str, Any], auth: Any = None) -> None:
    state = getattr(sio, "omnicee_state", None)
    svc = getattr(state, "auth", None)
    if svc is None:
        raise socketio.exceptions.ConnectionRefusedError("service starting")
    cfg = getattr(state, "settings", None) or get_settings()
    if not cfg.PUBLIC_DASHBOARD_READ:
        creds = auth if isinstance(auth, dict) else {}
        headers = {"x-app-token": str(creds.get("appToken") or ""),
                   "x-session-token": str(creds.get("sessionToken") or "")}
        if not await asyncio.to_thread(svc.has_valid_credentials, headers):
            raise socketio.exceptions.ConnectionRefusedError("authentication required")
    ready = state is not None and getattr(state, "engine", None) is not None
    try:
        await sio.emit("engine_ready", {"ok": ready}, to=sid)
    except Exception:
        log.exception("engine_ready emit failed")


@sio.on("subscribe")
async def on_subscribe(sid: str, data: Any = None) -> None:
    channels = data.get("channels") if isinstance(data, dict) else None
    try:
        await sio.emit("subscribed", {"ok": True, "channels": channels or []}, to=sid)
    except Exception:
        log.exception("subscribed ack failed")


@sio.on("get_history")
async def on_get_history(sid: str, data: Any = None) -> None:
    """Recent signals + current market rows, replayed on (re)connect."""
    state = getattr(sio, "omnicee_state", None)
    limit = int(data.get("limit") or 40) if isinstance(data, dict) else 40
    db = getattr(state, "db", None)
    fm = getattr(state, "feed_manager", None)
    try:
        signals = await asyncio.to_thread(db.get_signals, limit=limit) if db else []
    except Exception:
        log.exception("get_history signals query failed")
        signals = []
    try:
        rows = fm.resolved_market_rows() if fm else []
    except Exception:
        log.exception("get_history market rows failed")
        rows = []
    try:
        await sio.emit("history", {"signals": signals, "market": rows,
                                   "serverTime": int(time.time() * 1000)}, to=sid)
    except Exception:
        log.exception("history emit failed")


@sio.on("heartbeat")
async def on_heartbeat(sid: str, data: Any = None) -> None:
    try:
        await sio.emit("heartbeat_ack",
                       {"t": data.get("t") if isinstance(data, dict) else None,
                        "serverTime": int(time.time() * 1000)}, to=sid)
    except Exception:
        log.exception("heartbeat ack failed")


# ------------------------------------------------------------------ assembly
async def start_backend(app) -> dict[str, Any]:
    """Create feeds + orchestrator and spawn their tasks. Called from lifespan."""
    cfg = app.state.settings
    bus = app.state.bus
    db = app.state.db

    async def emit(channel: str, payload: Any) -> None:
        await bus.emit(channel, payload)

    fm = FeedManager(cfg, bus, emit)
    app.state.feed_manager = fm

    # Seed from crash cache
    cached = fm.persist.load_candles()
    if cached:
        stores = cached.get("candleStores") or {}
        for sym, tfs in stores.items():
            for tf, rows in tfs.items():
                if sym == "XAUUSD":   # bars cached from the gold future must not come back
                    rows = [r for r in rows if r.get("source") != "yahoo"]
                fm.store.seed(sym, tf, rows)
        for sym, row in (cached.get("lastPrices") or {}).items():
            fm.store.last_prices[sym] = row
        log.info("cache warm: %d symbols restored", len(stores))

    cot_report = CotReport()
    cot_feed = CotFeed(cot_report)
    market_info = MarketInfoPoller()
    calendar = CalendarPoller(cfg.FINNHUB_API_KEY, cfg.FMP_API_KEY)
    myfxbook_feed = MyfxbookFeed(cfg.MYFXBOOK_EMAIL, cfg.MYFXBOOK_PASSWORD)
    app.state.cot_feed = cot_feed
    app.state.market_info = market_info
    app.state.calendar = calendar
    app.state.myfxbook_feed = myfxbook_feed

    symbols = cfg.symbols
    engine = Orchestrator(cfg, bus, db, fm, cot_feed, market_info, calendar, myfxbook_feed)
    app.state.engine = engine

    app.state.alerts = engine.alerts

    monitor = DataIntegrityMonitor()
    feeds: list[Any] = []

    def spawn_feed(feed) -> None:
        feeds.append(feed)
        fm.register(feed.name, feed.stats)
        fm.spawn(supervise(feed.name, feed.run, feed.stats))

    if not cfg.DISABLE_DERIV:
        spawn_feed(DerivFeed(cfg.DERIV_APP_ID, symbols, fm.on_price, fm.on_candles))
    spawn_feed(BinanceFeed(symbols, fm.on_price))
    if cfg.FINNHUB_API_KEY:
        spawn_feed(FinnhubWS(cfg.FINNHUB_API_KEY, symbols, fm.on_price))
    if not cfg.DISABLE_HISTORY:
        history = HistoryBackfill(fm, symbols, cfg.timeframes, cfg.TWELVE_DATA_API_KEY)
        app.state.history = history
        spawn_feed(history)
    app.state.intel = IntelService(fm, symbols)
    if not cfg.DISABLE_NEWSDESK:
        desk = NewsDesk([*DEFAULT_SOURCES, *wire_sources(), *finnhub_sources(cfg.FINNHUB_API_KEY), *extra_sources(cfg.NEWS_EXTRA_FEEDS)],
                        emit=fm.emit, symbols=symbols)
        app.state.newsdesk = desk
        spawn_feed(desk)
    if not cfg.DISABLE_SCANNER:
        scanner = ChartScanner(fm, symbols, cfg.timeframes, fm.emit, cfg.SCANNER_INTERVAL_S, db=app.state.db)
        scanner.state = app.state
        app.state.scanner = scanner
        spawn_feed(scanner)
    if not cfg.DISABLE_KRAKEN:
        spawn_feed(KrakenFeed(symbols, fm.on_price))
    if cfg.TWELVE_DATA_API_KEY and not cfg.DISABLE_TWELVE_DATA:
        spawn_feed(TwelveDataPoller(cfg.TWELVE_DATA_API_KEY, symbols, fm.on_price,
                                    cfg.TWELVE_DATA_DAILY_BUDGET))
    if cfg.STOCKDATA_API_TOKEN and not cfg.DISABLE_STOCKDATA:
        spawn_feed(StockDataPoller(cfg.STOCKDATA_API_TOKEN, symbols, fm.on_price,
                                   cfg.STOCKDATA_DAILY_BUDGET))
    if not cfg.DISABLE_YAHOO_QUOTES:
        spawn_feed(YahooQuotePoller(symbols, fm.on_price))
    if not cfg.DISABLE_EXCHANGERATE:
        spawn_feed(ExchangeRatePoller(fm.on_price))
    if not cfg.DISABLE_FRANKFURTER:
        spawn_feed(FrankfurterPoller(fm.on_price))
    if not cfg.DISABLE_BIQUOTE:
        spawn_feed(BiQuotePoller(symbols, fm.on_price))
    if not cfg.DISABLE_TRADINGVIEW:
        spawn_feed(TradingViewPoller(symbols, fm.on_price))
    spawn_feed(market_info)
    spawn_feed(calendar)
    spawn_feed(cot_feed)
    if myfxbook_feed.enabled:
        spawn_feed(myfxbook_feed)
    if cfg.ALPHA_VANTAGE_API_KEY:
        spawn_feed(AlphaVantageSentiment(cfg.ALPHA_VANTAGE_API_KEY, emit))

    async def feed_health_loop() -> None:
        while True:
            try:
                report = monitor.check([f.stats for f in feeds], fm.store.all())
                report["feeds"] = [f.stats.as_dict() for f in feeds]
                await emit("feed_health", report)
            except Exception:
                log.exception("feed health loop failed")
            await asyncio.sleep(30)

    fm.spawn(engine.run())
    fm.spawn(app.state.diagnostics.run(bus))
    fm.spawn(fm.persist_loop())
    fm.spawn(feed_health_loop())
    fm.spawn(_socket_bridge(app))
    log.info("backend started: %d feeds, %d symbols", len(feeds), len(symbols))
    return {"feeds": len(feeds), "symbols": len(symbols)}
