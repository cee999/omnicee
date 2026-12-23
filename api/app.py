"""FastAPI application — the single OMNICee backend.

The Node edge has been fully retired (see render.yaml). This one process
now owns everything: feeds, auth, the Socket.IO bridge, the REST surface
in api/server.py, and the analytical pipeline below. `analyse()` is called
in-process from orchestrator/engine.py — nothing calls it over HTTP anymore.

Every route validates its body against the contracts module, so a
frontend/backend field-name disagreement is a 422 at the boundary rather than
a wrong number on a chart.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import time
import uuid
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from config import Settings, get_settings
from ensemble.calibration import Calibrator
from orchestrator.diagnostics import DiagnosticCollector
from orchestrator.startup_validator import StartupValidator
from services.apikeys import ApiKeyService
from services.auth import AuthBackendUnavailable, AuthService
from services.db import Database
from services.ratelimit import Decision, RateLimiter, Tier, classify, client_ip

log = logging.getLogger("omnicee.api")

SERVICE_VERSION = "0.1.0"
_STARTED_AT = time.time()


async def _run_startup_validation(app: FastAPI) -> None:
    """Background readiness checks. Never blocks boot (Render's health probe
    must be answered promptly) and never kills the process: the verdict is
    logged and exposed on /api/system-status."""
    try:
        app.state.startup_report = await StartupValidator(
            app.state.settings, app.state.db).run_all_checks()
    except Exception:
        log.exception("startup validation crashed")
        app.state.startup_report = {"passed": False, "criticalIssues": ["startup validation crashed"],
                                    "warnings": []}


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_settings()
    app.state.settings = cfg
    app.state.calibrator = Calibrator(min_samples=cfg.CALIBRATION_MIN_SAMPLES)
    log.info(
        "brain starting",
        extra={"env": cfg.NODE_ENV, "symbols": len(cfg.symbols), "version": SERVICE_VERSION},
    )
    # Always present, engine or not: the auth middleware and /api/system-status
    # depend on them. Database connects lazily and is inert without MONGODB_URI.
    app.state.diagnostics = DiagnosticCollector()
    app.state.limiter = RateLimiter()
    app.state.startup_report = None
    app.state.db = Database(
        cfg.MONGODB_URI, cfg.MONGODB_DB, cfg.MONGODB_MAX_POOL,
        cfg.MONGODB_SIGNAL_TTL_DAYS, cfg.MONGODB_TELEMETRY_TTL_DAYS,
        cfg.DISABLE_MONGO_SIGNALS)
    app.state.auth = AuthService(cfg, app.state.db)
    app.state.apikeys = ApiKeyService(app.state.db)
    # Socket handlers read their services from here. Set unconditionally: without
    # it, engine-less mode refuses every socket as "service starting" although the
    # connect handler is written to answer ``engine_ready: false`` instead.
    sio.omnicee_state = app.state
    validator_task = asyncio.create_task(_run_startup_validation(app))
    # ---- full backend wiring (feeds + engine + socket bridge) ----
    # Never under pytest: live WS feeds would keep the loop alive forever.
    if not cfg.DISABLE_ENGINE and cfg.NODE_ENV != "test":
        from services.bus import EventBus

        from .server import start_backend

        app.state.bus = EventBus()
        app.state.backend = await start_backend(app)
    yield
    validator_task.cancel()
    with suppress(asyncio.CancelledError):
        await validator_task
    engine = getattr(app.state, "engine", None)
    if engine:
        engine.stop()
    fm = getattr(app.state, "feed_manager", None)
    if fm:
        await fm.stop()
    log.info("brain shutting down")


_IS_PROD = get_settings().is_production

app = FastAPI(
    title="OMNICee Brain",
    version=SERVICE_VERSION,
    description="OMNICee backend: feeds, analysis engine, REST + Socket.IO, and the dashboard.",
    lifespan=lifespan,
    docs_url=None if _IS_PROD else "/docs",
    redoc_url=None,
    openapi_url=None if _IS_PROD else "/openapi.json",
)
# Compress JSON/HTML/JS responses. The scanner snapshot is ~120 KB of JSON polled every few
# seconds, which is real money on a mobile data plan; gzip makes it roughly a tenth of that.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)


def _rate_limited(request: Request, d: Decision, bucket: str) -> JSONResponse:
    """429 with Retry-After. Logs the first denial per key per minute, not each."""
    retry = max(1, math.ceil(d.retry_after_s))
    if d.should_log:
        log.warning("rate limited",
                    extra={"bucket": bucket, "path": request.url.path, "method": request.method,
                           "limit_per_min": d.limit,
                           "request_id": getattr(request.state, "request_id", None)})
    return JSONResponse(
        status_code=429,
        content={"error": "rate limit exceeded", "retryAfterSec": retry,
                 "requestId": getattr(request.state, "request_id", None)},
        headers={"retry-after": str(retry), "x-ratelimit-limit": str(d.limit),
                 "x-ratelimit-remaining": "0"})


@app.middleware("http")
async def dashboard_auth(request: Request, call_next):
    """Rate limiting + dashboard auth policy (see AuthService.requires_credentials).

    Order matters. A per-IP flood guard runs *before* authentication so that an
    unauthenticated flood cannot reach the session lookup (a Mongo read). The
    per-identity READ/WRITE limit runs *after*, keyed on the credential that
    validated, so one office behind a shared IP is not throttled as one client.

    Registered before ``request_context`` on purpose: Starlette runs the
    last-registered middleware outermost, so a 401/429 from here still gets a
    request id, timing and security headers.
    """
    path = request.url.path
    auth: AuthService | None = getattr(request.app.state, "auth", None)
    if auth is None:
        if path.startswith("/api/"):  # lifespan has not finished: fail closed
            return JSONResponse(status_code=503, content={"error": "service starting"})
        return await call_next(request)

    cfg: Settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.limiter
    tier = classify(request.method, path) if cfg.RATE_LIMIT_ENABLED else None
    ip = client_ip(request.headers.get("x-forwarded-for"),
                   request.client.host if request.client else None, cfg.TRUSTED_PROXY_HOPS)
    request.state.client_ip = ip

    if tier is not None and tier is not Tier.EA:
        d = limiter.hit(f"ip:{ip}", cfg.RATE_LIMIT_IP_PER_MIN)
        if not d.allowed:
            return _rate_limited(request, d, "ip")
    if tier is Tier.AUTH or tier is Tier.EA:
        limit = cfg.RATE_LIMIT_AUTH_PER_MIN if tier is Tier.AUTH else cfg.EA_RATE_LIMIT_PER_MIN
        d = limiter.hit(f"{tier.value}:{ip}", limit)
        if not d.allowed:
            return _rate_limited(request, d, tier.value)
        request.state.ratelimit = d

    identity: str | None = None
    if auth.requires_credentials(request.method, path):
        # Credential checks can hit Mongo (sync driver): keep them off the loop.
        try:
            identity = await asyncio.to_thread(auth.authenticate, request.headers)
        except AuthBackendUnavailable:
            # Not a logout: the session store is down. 503 tells the client to
            # keep its login and retry; 401 would wipe it.
            log.warning("session store unavailable", extra={"path": path})
            return JSONResponse(status_code=503, headers={"retry-after": "5"},
                                content={"error": "auth backend unavailable", "retryable": True,
                                         "requestId": getattr(request.state, "request_id", None)})
        if identity is None:
            # Say WHY, in the log line itself: "no_credentials" = the browser sent no
            # token (not logged in / stale page); "invalid_session" = a token was sent but
            # the server has no live session for it.
            h = request.headers
            sent = bool(h.get("x-session-token") or h.get("x-app-token")
                        or (h.get("authorization") or "").lower().startswith("bearer "))
            reason = "invalid_session" if sent else "no_credentials"
            log.warning("401 %s %s reason=%s", request.method, path, reason,
                        extra={"path": path, "method": request.method, "reason": reason,
                               "request_id": getattr(request.state, "request_id", None)})
            return JSONResponse(status_code=401, content={
                "error": "authentication required", "reason": reason,
                "requestId": getattr(request.state, "request_id", None)})

    if tier is Tier.READ or tier is Tier.WRITE:
        limit = (cfg.RATE_LIMIT_READ_PER_MIN if tier is Tier.READ
                 else cfg.RATE_LIMIT_WRITE_PER_MIN)
        d = limiter.hit(f"{tier.value}:{identity or ip}", limit)
        if not d.allowed:
            return _rate_limited(request, d, tier.value)
        request.state.ratelimit = d
    return await call_next(request)


_HOST_RE = re.compile(r"^[A-Za-z0-9.\-]+(:\d{1,5})?$")


def _content_security_policy(request: Request) -> str:
    """What the browser may load and contact.

    Scripts: this app and TradingView's embed loader. Connections: this app, its own websocket, and
    the one third-party feed the browser reads directly (the weekly economic calendar). No wildcard
    https: for connections or images, so injected script has nowhere to send data.
    """
    host = request.headers.get("host", "")
    ws = f" wss://{host}" if _HOST_RE.match(host) else ""
    if not _IS_PROD and _HOST_RE.match(host):
        ws += f" ws://{host}"
    return (
        "default-src 'self'; script-src 'self' https://s3.tradingview.com; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https:; font-src 'self' data:; "
        f"connect-src 'self'{ws} https://nfs.faireconomy.media; "
        "frame-src https://*.tradingview.com https://*.tradingview-widget.com; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'")


@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    request.state.request_id = rid
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("unhandled error", extra={"request_id": rid, "path": request.url.path})
        return JSONResponse(
            status_code=500,
            content={"error": "internal error", "requestId": rid},
            headers={"x-request-id": rid},
        )
    response.headers["x-request-id"] = rid
    rl: Decision | None = getattr(request.state, "ratelimit", None)
    if rl is not None:
        response.headers["x-ratelimit-limit"] = str(rl.limit)
        response.headers["x-ratelimit-remaining"] = str(rl.remaining)
    response.headers["x-response-time-ms"] = f"{(time.perf_counter() - started) * 1000:.1f}"
    # The app shell must never be served from a browser's heuristic cache, or a deploy is invisible.
    if request.method == "GET" and request.url.path in ("/", "/index.html", "/sw.js", "/manifest.json", "/manifest.webmanifest"):
        response.headers["cache-control"] = "no-cache"
    # Built files carry a content hash in their name, so a browser may keep them for good.
    elif request.method == "GET" and request.url.path.startswith("/assets/") and response.status_code == 200:
        response.headers["cache-control"] = "public, max-age=31536000, immutable"
    response.headers.setdefault("x-content-type-options", "nosniff")
    response.headers.setdefault("referrer-policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("x-frame-options", "DENY")
    response.headers.setdefault("permissions-policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("cross-origin-opener-policy", "same-origin")
    response.headers.setdefault("content-security-policy", _content_security_policy(request))
    if _IS_PROD:
        response.headers.setdefault("strict-transport-security",
                                    "max-age=31536000; includeSubDomains")
    return response


@app.get("/health", tags=["ops"])
async def health(settings: Settings = Depends(get_settings)) -> dict[str, object]:
    """Liveness + readiness. Never requires auth — Render polls it."""
    cal = getattr(app.state, "calibrator", None)
    return {
        "status": "ok",
        "service": settings.SERVICE_NAME,
        "version": SERVICE_VERSION,
        "env": settings.NODE_ENV,
        "uptimeSec": round(time.time() - _STARTED_AT, 1),
        "commit": (os.environ.get("RENDER_GIT_COMMIT") or "")[:7] or None,
        "symbols": settings.symbols,
        "timeframes": settings.timeframes,
        "calibration": cal.report.as_dict() if cal else None,
    }


# ---- full public surface (replaces the Node api/server.js routes) ----
from .admin import router as admin_router  # noqa: E402
from .server import router as api_router  # noqa: E402
from .server import sio  # noqa: E402
from .v1 import V1Error  # noqa: E402
from .v1 import router as v1_router  # noqa: E402

app.include_router(api_router)
app.include_router(admin_router)
app.include_router(v1_router)


@app.exception_handler(V1Error)
async def v1_error_handler(request: Request, exc: V1Error) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status,
        content={"error": exc.code, "message": exc.message,
                 "requestId": getattr(request.state, "request_id", None)},
        headers=exc.headers)

@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 with the problem locations and messages only.

    FastAPI's default handler echoes the rejected ``input`` back. For a body
    holding ``NaN`` or ``Infinity`` that echo is not valid JSON, so the response
    itself crashed into a 500 instead of the 422 the caller earned. Echoing input
    would also reflect secrets a client put in a wrong field.
    """
    return JSONResponse(
        status_code=422,
        content={"detail": [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]}
                            for e in exc.errors()]})


from .system import router as system_router  # noqa: E402

app.include_router(system_router)

import socketio as _socketio  # noqa: E402

# Combined ASGI entrypoint: Socket.IO at /socket.io/*, FastAPI elsewhere.
asgi = _socketio.ASGIApp(sio, other_asgi_app=app, socketio_path="socket.io")


@app.get("/api/socket-health", tags=["ops"], include_in_schema=False)
async def socket_health() -> dict[str, object]:
    return {"ok": True, "transport": "socket.io", "path": "socket.io"}


# ---- static React dashboard (webapp-react/dist), built at deploy time ----
# The Node service used to serve this; now FastAPI does. Mounted last so
# /api/*, /health and /docs always win.
from pathlib import Path as _Path  # noqa: E402

# api/app.py -> parents[0]=api, [1]=repo root
_DIST = _Path(__file__).resolve().parents[1] / "webapp-react" / "dist"
if _DIST.is_dir():
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=str(_DIST), html=True), name="dashboard")
    log.info("serving React dashboard from %s", _DIST)
else:
    log.info("webapp-react/dist not found — API-only mode")


def run() -> None:  # pragma: no cover - entrypoint
    import uvicorn

    cfg = get_settings()
    uvicorn.run(
        "api.app:asgi",
        host="0.0.0.0",  # nosec B104 - the container must listen on all interfaces behind Render's proxy
        port=int(os.environ.get("PORT", cfg.PORT)),
        log_level=cfg.LOG_LEVEL if cfg.LOG_LEVEL != "warn" else "warning",
        workers=1,
    )
