"""FastAPI application — the single OMNICee backend.

The Node edge has been fully retired (see render.yaml). This one process
now owns everything: feeds, auth, the Socket.IO bridge, the REST surface
in api/server.py, and the analytical pipeline below. `analyse()` is called
in-process from orchestrator/engine.py — nothing calls it over HTTP anymore.

The /v1/analyze, /v1/calibration/fit and /v1/agents routes below (plus the
BRAIN_SHARED_SECRET gate on them) are a leftover from the old two-service
split, where a separate Node process called this brain over the network.
They are dead code in the current single-service architecture: harmless,
but candidates for removal rather than a boundary anything still depends on.

Every route validates its body against the contracts module, so a
frontend/backend field-name disagreement is a 422 at the boundary rather than
a wrong number on a chart.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from config import Settings, get_settings
from contracts.market import MarketSnapshot
from contracts.signals import AnalysisResult
from ensemble.calibration import Calibrator
from orchestrator.diagnostics import DiagnosticCollector
from orchestrator.startup_validator import StartupValidator
from pipeline import PipelineDeps, analyse
from risk.gates import AccountState
from services.auth import AuthService
from services.db import Database

log = logging.getLogger("omnicee.api")

SERVICE_VERSION = "0.1.0"
_STARTED_AT = time.time()


class AccountStatePayload(BaseModel):
    balance: float = Field(default=0.0, ge=0.0)
    daily_pnl_pct: float = 0.0
    drawdown_pct: float = Field(default=0.0, ge=0.0)
    consecutive_losses: int = Field(default=0, ge=0)
    trades_today: int = Field(default=0, ge=0)
    open_positions: int = Field(default=0, ge=0)

    def to_state(self) -> AccountState:
        return AccountState(
            balance=self.balance,
            daily_pnl_pct=self.daily_pnl_pct,
            drawdown_pct=self.drawdown_pct,
            consecutive_losses=self.consecutive_losses,
            trades_today=self.trades_today,
            open_positions=self.open_positions,
            known=True,
        )


class AnalyzeRequest(BaseModel):
    snapshot: MarketSnapshot
    account: AccountStatePayload | None = None
    # Engine context for context-aware agents (news, COT, sentiment, calendar).
    external: dict[str, Any] = Field(default_factory=dict)


class CalibrationFitRequest(BaseModel):
    """Closed outcomes used to refit the probability curve."""

    scores: list[float] = Field(..., min_length=1, max_length=50_000)
    wins: list[int] = Field(..., min_length=1, max_length=50_000)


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
    app.state.startup_report = None
    app.state.db = Database(
        cfg.MONGODB_URI, cfg.MONGODB_DB, cfg.MONGODB_MAX_POOL,
        cfg.MONGODB_SIGNAL_TTL_DAYS, cfg.MONGODB_TELEMETRY_TTL_DAYS,
        cfg.DISABLE_MONGO_SIGNALS)
    app.state.auth = AuthService(cfg, app.state.db)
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


def require_secret(
    x_brain_secret: Annotated[str | None, Header()] = None,
    settings: Settings = Depends(get_settings),
) -> None:
    """Constant-time shared-secret check, guarding the dead /v1/* routes below.

    Nothing in this service's own runtime sends this header — analyse() is
    called in-process now, not over HTTP. BRAIN_SHARED_SECRET is optional
    (config.py does not require it, unlike EA_SECRET/MONGODB_URI), so with
    no secret configured this check no-ops rather than blocking boot.
    """
    expected = settings.BRAIN_SHARED_SECRET
    if not expected:
        if settings.is_production:  # pragma: no cover - config guards this
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "secret not configured")
        return
    if not x_brain_secret or not secrets.compare_digest(x_brain_secret, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or missing brain secret")


@app.middleware("http")
async def dashboard_auth(request: Request, call_next):
    """Enforce the dashboard auth policy (see AuthService.requires_credentials).

    Registered before ``request_context`` on purpose: Starlette runs the
    last-registered middleware outermost, so a 401 from here still gets a
    request id, timing and security headers.
    """
    path = request.url.path
    auth: AuthService | None = getattr(request.app.state, "auth", None)
    if auth is None:
        if path.startswith("/api/"):  # lifespan has not finished: fail closed
            return JSONResponse(status_code=503, content={"error": "service starting"})
        return await call_next(request)
    # Credential checks can hit Mongo (sync driver): keep them off the loop.
    if auth.requires_credentials(request.method, path) and not await asyncio.to_thread(
            auth.has_valid_credentials, request.headers):
        log.info("unauthenticated request rejected",
                 extra={"path": path, "method": request.method,
                        "request_id": getattr(request.state, "request_id", None)})
        return JSONResponse(status_code=401, content={
            "error": "authentication required",
            "requestId": getattr(request.state, "request_id", None)})
    return await call_next(request)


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
    response.headers["x-response-time-ms"] = f"{(time.perf_counter() - started) * 1000:.1f}"
    response.headers.setdefault("x-content-type-options", "nosniff")
    response.headers.setdefault("referrer-policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("x-frame-options", "DENY")
    response.headers.setdefault("permissions-policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("cross-origin-opener-policy", "same-origin")
    response.headers.setdefault(
        "content-security-policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self' data:; connect-src 'self' wss: https:; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'")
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
        "symbols": settings.symbols,
        "timeframes": settings.timeframes,
        "calibration": cal.report.as_dict() if cal else None,
        "authRequired": bool(settings.BRAIN_SHARED_SECRET),
    }


@app.post(
    "/v1/analyze",
    response_model=AnalysisResult,
    dependencies=[Depends(require_secret)],
    tags=["analysis"],
)
async def analyze(req: AnalyzeRequest, request: Request) -> AnalysisResult:
    """Analyse one symbol. Always 200 with a body — `signal` is null when
    nothing fired, and `blockedReasons` says why."""
    deps = PipelineDeps(settings=app.state.settings, calibrator=app.state.calibrator)
    account = req.account.to_state() if req.account else AccountState()
    return await analyse(
        req.snapshot, deps, account=account, request_id=request.state.request_id,
        external=req.external,
    )


@app.post("/v1/calibration/fit", dependencies=[Depends(require_secret)], tags=["analysis"])
async def fit_calibration(req: CalibrationFitRequest) -> dict[str, object]:
    """Refit the score-to-probability curve on closed trade outcomes."""
    if len(req.scores) != len(req.wins):
        raise HTTPException(422, "scores and wins must be the same length")
    report = app.state.calibrator.fit(req.scores, req.wins)
    return report.as_dict()


@app.get("/v1/agents", dependencies=[Depends(require_secret)], tags=["analysis"])
async def list_agents() -> list[dict[str, object]]:
    """Introspection for the UI's pipeline view."""
    from agents.registry import build_agents

    return [
        {"name": a.name, "baseWeight": a.base_weight, "minBars": a.min_bars}
        for a in build_agents()
    ]


# ---- full public surface (replaces the Node api/server.js routes) ----
from .server import router as api_router  # noqa: E402
from .server import sio  # noqa: E402

app.include_router(api_router)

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
        host="0.0.0.0",
        port=int(os.environ.get("PORT", cfg.PORT)),
        log_level=cfg.LOG_LEVEL if cfg.LOG_LEVEL != "warn" else "warning",
        workers=1,
    )
