"""Orchestrator: the analysis engine loop.

Wires feeds -> market snapshot -> the Stage-1 pipeline (regime -> agents ->
consensus -> gates -> levels -> calibration) -> the new validation stack
(Monte Carlo, Bayesian, statistical, walk-forward, ensemble) -> risk stack
-> institutional gates -> dispatch.

Non-negotiables honoured here:
  * signals are emitted only when every layer agrees; WAIT otherwise
  * "nothing fired" and "it crashed" are distinguishable (audit trail)
  * exceptions in the loop are logged and surfaced via `engine_telemetry`
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np

from agents.registry import build_agents
from config import Settings
from contracts.market import Candle, MarketSnapshot, Series
from contracts.signals import Direction, Levels
from engines.pipeline import (
    OpportunityRanker,
    build_trade_plan,
    detect_compression,
    detect_traps,
    evaluate_gold_desk,
    institutional_gates,
    intermarket_check,
    select_strategy,
    should_dampen_breakout,
)
from ensemble.calibration import Calibrator, training_pairs
from ensemble.validation import (
    bayesian_posterior,
    ensemble_gate,
    monte_carlo_validate,
    statistical_validate,
    walk_forward,
)
from feeds.news import fetch_news
from pipeline import PipelineDeps, analyse
from risk.gates import AccountState
from risk.stack import CorrelationFilter, DrawdownGuard, PositionSizer, SessionFilter
from services.alerts import AlertDispatcher
from services.bus import EventBus
from services.db import Database

from .audit import AuditTrail
from .lifecycle import ActiveSignal, Settlement, SignalLifecycle, active_from_doc
from .verdict import build_verdict, error_verdict, no_data_verdict

log = logging.getLogger(__name__)

def _utc(moment: Any) -> datetime | None:
    """A stored ``closedAt`` as an aware UTC datetime (Mongo returns naive UTC); None if unusable."""
    if not isinstance(moment, datetime):
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def consecutive_losses(outcomes: list[dict[str, Any]], symbol: str, *,
                       since: datetime | None = None) -> int:
    """Current loss streak on ``symbol``; ``outcomes`` is newest first.

    A win ends the streak. Break-even neither extends nor ends it, the same rule
    ``DrawdownGuard.record`` applies. Outcomes recorded without a symbol (older
    rows, or signals that had expired) cannot be attributed and are skipped.

    With ``since`` the streak is a cool-off, not a verdict for life: only outcomes
    closed at or after it count, and one whose close time is unknown cannot be
    shown to be recent so it is left out. The gate blocks a symbol on a streak,
    and a blocked symbol emits no signals and so records no win -- without a
    bound, the third loss would lock the symbol out for good.
    """
    streak = 0
    for row in outcomes:
        if row.get("symbol") != symbol:
            continue
        if since is not None:
            closed = _utc(row.get("closedAt"))
            if closed is None or closed < since:
                continue
        if row.get("outcome") == "LOSS":
            streak += 1
        elif row.get("outcome") == "WIN":
            break
    return streak


def trades_closed_last_hour(outcomes: list[dict[str, Any]], now: datetime | None = None) -> int:
    """Closed trades reported in the last hour, all symbols.

    Same meaning as ``trades_today`` (a trade counts when its outcome is
    recorded), so the gold desk's hourly overtrading limit and its daily cap
    measure the same thing. Emitted signals are deliberately not counted: the
    engine re-analyses every cycle, and a standing setup is not a new trade.
    """
    cutoff = (now or datetime.now(UTC)) - timedelta(hours=1)
    return sum(1 for row in outcomes if (closed := _utc(row.get("closedAt"))) is not None and closed >= cutoff)


def targets_from_levels(levels: Levels) -> list[dict[str, Any]]:
    """The pipeline's own take-profit, reported exactly as validated.

    The pipeline sets one target and derives `risk_reward` from it. Reporting
    anything else (invented R-multiples) makes the displayed TP, the signal's
    R:R and the price the Monte Carlo validator tests disagree with each other.
    """
    return [{"price": round(float(levels.take_profit), 6),
             "rr": float(levels.risk_reward), "closePct": 100}]


def wait_reasons(*, pipeline_reasons: list[str] | None, gates: dict[str, Any],
                 gold: dict[str, Any], directional: bool) -> list[str]:
    """Why a signal did not go out. Never empty: silence must not look like 'nothing fired'.

    The gold desk can block a signal every other gate approved; its causes used to
    be dropped, leaving a WAIT with no stated reason.
    """
    reasons = list(pipeline_reasons or []) + list(gates.get("failures") or [])
    if gold.get("hardBlock") or gold.get("softBlock"):
        reasons += [f"gold desk: {r}" for r in gold.get("blockReasons") or []]
    if not reasons:
        reasons.append("blocked, but no reason was recorded" if directional
                       else "no directional consensus")
    return reasons


class Orchestrator:
    def __init__(self, settings: Settings, bus: EventBus, db: Database,
                 feed_manager: Any, cot_report: Any, market_info: Any,
                 calendar: Any, myfxbook: Any = None) -> None:
        self.cfg = settings
        self.bus = bus
        self.db = db
        self.fm = feed_manager
        self.cot = cot_report
        self.market_info = market_info
        self.calendar = calendar
        self.myfxbook = myfxbook
        self.audit = AuditTrail(maxlen=500)
        self.agents = build_agents()
        self.calibrator = Calibrator(min_samples=settings.CALIBRATION_MIN_SAMPLES)
        self.correlation = CorrelationFilter(max_open=settings.MAX_OPEN_SIGNALS,
                                             max_correlated=settings.MAX_CORRELATED_SIGNALS)
        self.drawdown = DrawdownGuard(
            max_daily_loss_pct=settings.MAX_DAILY_LOSS_PCT,
            max_drawdown_pct=settings.MAX_DRAWDOWN_PCT,
            max_consec_loss=settings.MAX_CONSEC_LOSS,
            max_trades_per_day=settings.MAX_TRADES_PER_DAY)
        if db is not None and getattr(db, "enabled", False):
            saved = db.load_risk_state()
            if saved:
                self.drawdown.load_dict(saved)
        self.session = SessionFilter(require_killzone=settings.REQUIRE_KILLZONE)
        # 0.0 means "unknown": sizing refuses until a real balance arrives
        # (ACCOUNT_BALANCE env or the MT5 EA sync). Never invent a number.
        balance = settings.ACCOUNT_BALANCE
        if balance > 0:
            self.drawdown.set_balance(balance)
        self.sizer = PositionSizer(balance, settings.RISK_PCT_PER_TRADE, drawdown=self.drawdown)
        self.ranker = OpportunityRanker()
        self.alerts = AlertDispatcher(settings, db)
        self.dxy_prices: deque[float] = deque(maxlen=30)
        self.equity_prices: deque[float] = deque(maxlen=30)
        # Closed outcomes, newest first, refreshed once per cycle. Both the
        # calibrator and the per-symbol gates read this one snapshot.
        self._outcomes: list[dict[str, Any]] = []
        self._calibration_key: tuple[int, Any] | None = None
        # Live signals, so a setup that keeps passing every gate is announced once.
        self.lifecycle = SignalLifecycle(int(settings.SIGNAL_MAX_ACTIVE_HOURS * 3_600_000))
        self._lifecycle_seeded = False
        # The latest one-line answer per symbol; every configured symbol gets one each cycle.
        self.verdicts: dict[str, dict[str, Any]] = {}
        # Signals announced since boot, newest first. Serves the history when MongoDB cannot.
        self.recent_signals: deque[dict[str, Any]] = deque(maxlen=200)
        self._pending_outcomes: list[dict[str, Any]] = []  # auto outcomes the store refused, retried
        # Latest MT5 EA account sync (balance/equity) — makes gates and sizing
        # run on the real account. None until the EA pushes /api/ea/balance.
        self.account_state: dict[str, Any] | None = None
        self._running = False
        self._last_cycle_stats: dict[str, Any] = {}
        self._boot_ms = time.time() * 1000

    # -------------------------------------------------- risk state (live)
    @property
    def consec_loss(self) -> int:
        return self.drawdown.consec_loss

    @property
    def trades_today(self) -> int:
        return self.drawdown.trades_today

    @property
    def trades_last_hour(self) -> int:
        return trades_closed_last_hour(self._outcomes)

    def sync_balance(self, balance: float) -> None:
        """Real account balance from the EA: feeds sizing and drawdown."""
        self.drawdown.set_balance(balance)
        self.sizer.balance = balance
        self._persist_risk_state()

    def _symbol_loss_streak(self, symbol: str) -> int:
        since = datetime.now(UTC) - timedelta(hours=self.cfg.SYMBOL_LOSS_COOLDOWN_HOURS)
        return consecutive_losses(self._outcomes, symbol, since=since)

    def record_outcome(self, outcome: str, pnl_pct: float = 0.0) -> None:
        """A closed trade (WIN|LOSS|BE) updates the circuit breaker."""
        won = {"WIN": True, "LOSS": False}.get(outcome.upper())
        self.drawdown.record(pnl_pct, won)
        self._persist_risk_state()

    def _persist_risk_state(self) -> None:
        if self.db is not None and getattr(self.db, "enabled", False):
            self.db.save_risk_state(self.drawdown.to_dict())

    # ------------------------------------------------------------------ loop
    async def run(self) -> None:
        self._running = True
        log.info("analysis engine started", extra={"symbols": self.cfg.symbols})
        # Boot grace: let feeds warm up before the first cycle.
        grace = max(0.0, (self._boot_ms + self.cfg.BOOT_GRACE_MS - time.time() * 1000) / 1000)
        if grace:
            await asyncio.sleep(grace)
        interval = self.cfg.ANALYSIS_INTERVAL_MS / 1000.0
        while self._running:
            started = time.time()
            try:
                await self.cycle()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("analysis cycle crashed")
                await self.bus.emit("engine_telemetry", {"kind": "cycle_error", "at": int(time.time() * 1000)})
            elapsed = time.time() - started
            await asyncio.sleep(max(1.0, interval - elapsed))

    def stop(self) -> None:
        self._running = False

    # -------------------------------------------------------------- learning
    async def _refresh_learning(self) -> None:
        """Reload closed outcomes and refit the calibrator when they changed.

        ``confidence`` stays ``null`` until the calibrator has enough real
        outcomes; this is the only place that gives it any. An empty result never
        replaces a non-empty snapshot: ``get_outcomes`` returns ``[]`` both when
        there are none and when the store failed (it logs that), and a transient
        outage must not discard a fitted calibration.
        """
        if not self.db:
            return
        outcomes = await asyncio.to_thread(self.db.get_outcomes, 1000)
        if not outcomes and self._outcomes:
            return
        self._outcomes = outcomes
        key = (len(outcomes), outcomes[0].get("closedAt") if outcomes else None)
        if key == self._calibration_key:
            return
        scores, wins = training_pairs(outcomes)
        self.calibrator.fit(scores, wins)
        self._calibration_key = key

    async def _seed_lifecycle(self) -> None:
        """After a restart, restore the signals that are still live from storage so a
        redeploy does not re-announce them. Retried each cycle until the store answers."""
        if self._lifecycle_seeded or not self.db:
            return
        since_ms = int(time.time() * 1000) - self.lifecycle.max_age_ms
        reachable, rows = await asyncio.to_thread(self.db.get_signals_checked, None, 200, since_ms)
        if not reachable:
            return
        self.lifecycle.seed(s for s in map(active_from_doc, rows) if s is not None)
        self._lifecycle_seeded = True

    # ----------------------------------------------------------------- cycle
    async def cycle(self) -> None:
        t0 = time.time()
        try:
            await self._seed_lifecycle()
        except Exception:
            log.exception("signal lifecycle restore failed; will retry next cycle")
        try:
            await self._refresh_learning()
        except Exception:
            log.exception("learning refresh failed; keeping the previous outcomes and calibration")
        try:
            await self._flush_pending_outcomes()
        except Exception:
            log.exception("retrying unsaved outcomes failed; will try next cycle")
        outcomes = {"analyzed": 0, "signaled": 0, "repeated": 0, "waited": 0, "errors": 0}
        rows = self.fm.resolved_market_rows()
        if not rows:
            self._mark_no_data(self.cfg.symbols, "no live prices have arrived yet")
            await self.bus.emit("engine_telemetry", {"kind": "no_prices", "at": int(time.time() * 1000)})
            return
        try:
            news_articles = await fetch_news(limit=30)
        except Exception:
            log.exception("news fetch failed (non-fatal)")
            news_articles = []
        for row in rows:
            sym = row["symbol"]
            try:
                if sym == self.cfg.DXY_SYMBOL and row.get("price"):
                    self.dxy_prices.append(float(row["price"]))
                if sym == self.cfg.EQUITY_INDEX_SYMBOL and row.get("price"):
                    self.equity_prices.append(float(row["price"]))
                result = await self._analyze_symbol(sym, news_articles)
                outcomes["analyzed"] += 1
                if result.get("duplicateOf"):
                    outcomes["repeated"] += 1
                elif result.get("action") in ("LONG", "SHORT", "BUY", "SELL"):
                    outcomes["signaled"] += 1
                else:
                    outcomes["waited"] += 1
            except Exception as exc:
                outcomes["errors"] += 1
                log.exception("analysis failed for %s", sym)
                self.verdicts[sym] = error_verdict(sym, f"{type(exc).__name__}: {exc}", int(time.time() * 1000))
                self.audit.record({"kind": "symbol_error", "symbol": sym, "error": str(exc)[:200]})
        self._mark_no_data([s for s in self.cfg.symbols if s not in {r["symbol"] for r in rows}],
                           "no live price for this symbol")
        self.ranker.prune(self.cfg.symbols)
        self._last_cycle_stats = {**outcomes, "durationMs": round((time.time() - t0) * 1000, 1),
                                  "at": int(time.time() * 1000)}
        await self.bus.emit("engine_telemetry", {"kind": "cycle", **self._last_cycle_stats})

    # ------------------------------------------------------------- snapshot
    def _build_snapshot(self, symbol: str) -> MarketSnapshot | None:
        series: dict[str, Series] = {}
        for tf in self.cfg.timeframes:
            rows = self.fm.store.get(symbol, tf)
            if len(rows) < 60:
                continue
            # CandleStore admits only valid, unique, time-ordered bars, so this
            # cannot drop rows; a failure here is a bug and must surface (the
            # cycle logs it per symbol) rather than silently thin the series.
            candles = [Candle(time=int(c["time"]), open=float(c["open"]),
                              high=float(c["high"]), low=float(c["low"]),
                              close=float(c["close"]), volume=float(c.get("volume") or 0.0))
                       for c in rows[-300:]]
            series[tf] = Series(symbol=symbol, timeframe=tf, candles=candles)
        if not series:
            return None
        last_row = self.fm.store.last_prices.get(symbol, {})
        spread = None
        if last_row.get("bid") and last_row.get("ask"):
            spread = float(last_row["ask"]) - float(last_row["bid"])
        return MarketSnapshot(symbol=symbol, series=series, spread=spread,
                              source=f"python-feeds:{last_row.get('source') or 'unknown'}",
                              last_tick_ms=last_row.get("atMs"))

    def _account(self) -> AccountState:
        """Live account state from the EA sync, or unknown (safe defaults)."""
        st = self.account_state
        if not st:
            return AccountState()
        balance = float(st.get("balance") or 0.0)
        if balance <= 0:
            return AccountState()
        self.drawdown._roll_day()
        return AccountState(
            balance=balance, known=True,
            daily_pnl_pct=self.drawdown.daily_pnl,
            drawdown_pct=self.drawdown.drawdown_pct(),
            consecutive_losses=self.drawdown.consec_loss,
            trades_today=self.drawdown.trades_today,
        )

    @staticmethod
    def _score_from_raw(raw: float) -> float:
        # raw in [-1, 1] -> desk score in [0, 100], 50 = no conviction. It is the STRENGTH
        # of the call, not its direction: the gates ask for a score of 75 or more, so a
        # signed score made a SHORT (negative raw) score at most 50 and never pass. The
        # calibrator is likewise trained on abs(raw).
        return float(np.clip(50.0 + abs(raw) * 50.0, 0.0, 100.0))

    # -------------------------------------------------------------- symbol
    async def _analyze_symbol(self, symbol: str, news_articles: list[dict[str, Any]]) -> dict[str, Any]:
        snapshot = self._build_snapshot(symbol)
        if snapshot is None:
            self.ranker.update(symbol, action="WAIT", reason="insufficient candles")
            self._mark_no_data([symbol], "not enough price history yet (needs 60 bars)")
            return {"action": "WAIT", "reason": "insufficient candles"}
        # Drop this symbol's live signal if price has ended it, so it stops counting
        # towards exposure even when no new signal arrives for the symbol.
        await self._settle_signal(symbol, snapshot)
        self.lifecycle.live_signal(symbol, **self._market_view(snapshot))

        # External context (feeds feed the sentiment agent through here)
        external: dict[str, Any] = {"articles": news_articles}
        if symbol in ("BTCUSDT", "ETHUSDT") and self.market_info and self.market_info.fear_greed:
            external["fearGreed"] = self.market_info.fear_greed
        try:
            cot = self.cot.parser.analyze(symbol) if self.cot else None
        except Exception:
            log.exception("cot analysis failed for %s", symbol)
            cot = None
        if cot:
            external["cot"] = cot
        if self.myfxbook and self.myfxbook.enabled:
            ratio = self.myfxbook.get_ratio(symbol)
            if ratio is not None:
                external["lsRatio"] = ratio
        events = self.calendar.upcoming(10) if self.calendar else []
        external["upcomingEvents"] = [
            {**e, "minutesAway": (float(e["time"]) - time.time() * 1000) / 60_000} for e in events]

        # ---- Stage-1 pipeline (regime -> agents -> consensus -> gates -> levels)
        deps = PipelineDeps(settings=self.cfg, calibrator=self.calibrator)
        result = await analyse(snapshot, deps, account=self._account(), external=external)
        consensus = result.consensus
        direction = consensus.direction
        votes = consensus.votes

        candles = self.fm.store.get(symbol, snapshot.primary().timeframe)
        candles_dict = {"open": [float(c["open"]) for c in candles],
                        "high": [float(c["high"]) for c in candles],
                        "low": [float(c["low"]) for c in candles],
                        "close": [float(c["close"]) for c in candles],
                        "volume": [float(c.get("volume") or 0.0) for c in candles],
                        "regime": result.regime.value}
        score = self._score_from_raw(consensus.raw_score)

        # ---- engines
        try:
            trap = detect_traps(candles_dict)
            comp = detect_compression(candles_dict)
        except Exception:
            log.exception("engine failure (traps/compression) for %s", symbol)
            trap, comp = {"traps": [], "activeTrap": None, "trapRisk": 0.0}, {"compressionScore": 0.0, "isCompressed": False, "biasHint": "NEUTRAL"}
        if direction is not Direction.FLAT:
            dampen = should_dampen_breakout(trap, direction.value)
            if dampen.get("dampen"):
                score *= float(dampen.get("factor", 1.0))
        dir_str = direction.value if direction is not Direction.FLAT else "WAIT"

        # engines/pipeline.py's select_strategy/institutional_gates were
        # written against the old Node-style regime dict (structure/
        # volatility/trend/tradeability/earlyWarning). The new pipeline's
        # AnalysisResult.regime is just the Regime enum — the richer detail
        # (direction/volatility axes, confidence) lives in
        # result.data_quality["regime"] (RegimeRead.as_dict()). Translate
        # once here rather than re-deriving it at every call site.
        _regime_detail = result.data_quality.get("regime") or {}
        _direction_axis = _regime_detail.get("directionAxis", "UNCLEAR")
        _volatility_axis = _regime_detail.get("volatilityAxis", "NORMAL")
        _regime_confidence = float(_regime_detail.get("confidence") or 0.0)
        regime_legacy = {
            "structure": {"TRENDING": "DIRECTIONAL", "RANGING": "RANGE"}.get(_direction_axis, "CHOP"),
            "volatility": {"HIGH": "EXPANSION", "COMPRESSED": "COMPRESSION"}.get(_volatility_axis, "NORMAL"),
            # No direct bull/bear read in the new contract — only meaningful
            # while the direction axis itself says TRENDING, using the
            # consensus direction as the closest available proxy.
            "trend": ({"LONG": "BULL_TREND", "SHORT": "BEAR_TREND"}.get(direction.value, "")
                      if _direction_axis == "TRENDING" else ""),
            # No direct tradeability score in the new contract — regime
            # confidence is the closest proxy (a confidently-read regime is
            # one worth sizing into; an UNCLEAR/low-confidence read should
            # gate down, which is what tradeability originally did).
            "tradeability": round(_regime_confidence * 100, 1),
            "earlyWarning": None,
        }
        strategy = select_strategy(regime_legacy, dir_str)
        inter = intermarket_check(symbol, dir_str, self.dxy_prices, self.equity_prices)
        session = self.session.check(symbol, news_events=events)

        # ---- levels: reuse the pipeline's when present, else build a plan
        entry = stop = None
        rr: float | None = None
        targets: list[dict[str, Any]] = []
        plan_method = None
        if result.signal is not None and result.signal.levels is not None:
            lv = result.signal.levels
            entry, stop = float(lv.entry), float(lv.stop_loss)
            rr = float(lv.risk_reward) if lv.risk_reward else None
            targets = targets_from_levels(lv)
            plan_method = "PIPELINE_LEVELS"
        elif direction is not Direction.FLAT and session.get("allowed"):
            price_now = self.fm.store.last_prices.get(symbol, {}).get("price") or float(candles[-1]["close"])
            plan = build_trade_plan(candles_dict, dir_str, {"zoneHigh": price_now, "zoneLow": price_now})
            p = plan.get("plan")
            if p:
                entry = p["entry"]["midPoint"]
                stop = p["stopLoss"]["price"]
                rr = p["targets"][0]["rr"] if p["targets"] else None
                targets = p["targets"]
                plan_method = p["stopLoss"]["method"]

        # ---- sizing (session-aware; the pipeline's sizing is informational here)
        risk_approved = direction is Direction.FLAT
        risk_failure: str | None = None
        effective_risk = 0.0
        if entry and stop and direction is not Direction.FLAT:
            sizing = self.sizer.size(symbol, entry, stop,
                                     session_mult=float(session.get("multiplier", 1.0)))
            risk_approved = bool(sizing.get("approved"))
            effective_risk = float((sizing.get("sizing") or {}).get("effectiveRiskPct", 0))
            if not risk_approved:
                risk_failure = sizing.get("reason")
            else:
                # Room alongside the signals already live on other symbols?
                room = self.correlation.check(symbol, dir_str, effective_risk,
                                              self._open_exposure(symbol))
                if not room["allowed"]:
                    risk_approved = False
                    risk_failure = f"exposure: {room['reason']}"

        # ---- validation layers
        # Pure CPU work (the Monte Carlo alone is thousands of paths). Run it on a
        # worker thread: feeds, the API and Socket.IO share this event loop, and
        # doing it inline froze all of them for the length of every symbol.
        history = self._outcomes[:200]  # walk_forward orders them chronologically itself

        def _validate() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
            mc = monte_carlo_validate(candles_dict, dir_str, entry or float(candles[-1]["close"]),
                                      stop or float(candles[-1]["close"]) * 0.99,
                                      [t["price"] for t in targets] or [float(candles[-1]["close"])],
                                      simulations=self.cfg.MC_SIMULATIONS,
                                      min_win_prob=self.cfg.MC_MIN_WIN_PROB,
                                      min_expected_r=self.cfg.MC_MIN_EXPECTED_R)
            bayes = bayesian_posterior(
                {"agentAgreement": consensus.agreement, "score": score,
                 "tradeability": regime_legacy["tradeability"],
                 "rr": rr or 0, "riskRejected": (not risk_approved) and direction is not Direction.FLAT},
                prior=self.cfg.BAYES_PRIOR, min_posterior=self.cfg.BAYES_MIN_POSTERIOR)
            stat = statistical_validate(candles_dict, dir_str, score,
                                        min_tests=self.cfg.STAT_MIN_TESTS,
                                        significance=self.cfg.STAT_SIGNIFICANCE)
            wf = walk_forward([o for o in history if o.get("symbol") == symbol] or history,
                              min_samples=self.cfg.WF_MIN_SAMPLES, min_wfe=self.cfg.WF_MIN_WFE)
            return mc, bayes, stat, wf

        mc, bayes, stat, wf = await asyncio.to_thread(_validate)
        ensemble = ensemble_gate({
            "monteCarlo": {"approved": mc["approved"], "score": (mc.get("winProbability") or 0) * 100,
                           "penalty": mc.get("penalty", 0),
                           "present": mc.get("winProbability") is not None},  # no simulation -> no vote, not a 0
            "bayesian": {"approved": bayes["approved"], "score": bayes["posterior"] * 100,
                         "penalty": bayes.get("penalty", 0)},
            "statistical": {"approved": stat["approved"], "score": stat["compositeScore"],
                            "penalty": stat.get("penalty", 0)},
            "walkForward": {"approved": True, "score": 70 if wf.get("robust") else 45,
                            "penalty": wf.get("penalty", 0), "present": bool(wf.get("sufficient"))},
            "session": {"approved": bool(session.get("allowed")),
                        "score": 80 if session.get("allowed") else 20,
                        "penalty": 0 if session.get("allowed") else 40, "present": True},
        }, signal_score=score, min_confidence=self.cfg.ENSEMBLE_MIN_SCORE)

        core_directions = {}
        for v in votes:
            if v.agent in ("smc", "mtf", "momentum") and v.ok:
                core_directions[v.agent] = v.direction.value
        gates = institutional_gates(
            score=score, rr=rr or 0,
            regime={"structure": regime_legacy["structure"],
                    "tradeability": regime_legacy["tradeability"]},
            risk_approved=risk_approved, effective_risk=effective_risk, risk_failure=risk_failure,
            consensus=consensus.agreement, ensemble=ensemble,
            learning_action=None, symbol_loss_streak=self._symbol_loss_streak(symbol),
            core_directions=core_directions, signal_direction=dir_str)
        gold = evaluate_gold_desk(symbol, dir_str, score, consec_loss=self.consec_loss,
                                  trades_today=self.trades_today, trades_last_hour=self.trades_last_hour,
                                  swarm_consensus=consensus.agreement, rr=rr)

        # ---- final action
        pipeline_fired = result.signal is not None and result.signal.state is not None \
            and direction is not Direction.FLAT
        approved = (pipeline_fired and gates["approved"] and ensemble["approved"]
                    and not gold.get("hardBlock") and not gold.get("softBlock"))
        final_action = dir_str if approved else "WAIT"

        sig_doc = {
            "id": f"sig-{uuid.uuid4().hex[:12]}",
            "symbol": symbol, "timeframe": snapshot.primary().timeframe,
            "action": final_action,
            "state": str(result.signal.state.value) if result.signal else "CANDIDATE",
            "score": {"final": round(score, 1),
                      "grade": "A" if score >= 85 else "B" if score >= 75 else "C" if score >= 65 else "D"},
            "confidence": result.signal.confidence if result.signal else None,
            "regime": result.regime,
            "consensus": {"direction": consensus.direction.value, "rawScore": consensus.raw_score,
                          "agreement": consensus.agreement, "participating": consensus.participating,
                          "failed": consensus.failed},
            "votes": [{"agent": v.agent, "direction": v.direction.value, "score": v.score,
                       "weight": v.weight, "confidence": v.confidence, "evidence": v.evidence,
                       "ok": v.ok} for v in votes],
            "entry": {"midPoint": entry} if entry is not None else None,
            "stopLoss": {"price": stop, "method": plan_method} if stop is not None else None,
            "targets": targets,
            "positionSize": result.signal.position_size if result.signal else None,
            "reasons": (result.signal.rationale if result.signal else result.blocked_reasons) or [],
            "engines": {"traps": trap, "compression": comp, "strategy": strategy,
                        "intermarket": inter, "session": session,
                        "monteCarlo": {k: v for k, v in mc.items() if k != "calibration"},
                        "bayesian": bayes,
                        "statistical": {k: v for k, v in stat.items() if k != "tests"},
                        "walkForward": wf, "ensemble": ensemble,
                        "institutionalGates": gates, "goldDesk": gold},
            "blockedReasons": [] if approved else wait_reasons(
                pipeline_reasons=result.blocked_reasons, gates=gates, gold=gold,
                directional=direction is not Direction.FLAT),
            "riskPct": round(effective_risk, 4) if effective_risk > 0 else None,
            "timestamp": int(time.time() * 1000),
        }
        verdict = build_verdict(sig_doc, min_score=self.cfg.MIN_SIGNAL_SCORE)
        sig_doc["verdict"] = verdict
        self.verdicts[symbol] = verdict
        self.ranker.update(symbol, action=final_action, score=round(score, 1),
                           reason=verdict["headline"],
                           regime=result.regime.value)
        # Only actionable signals go out on the `signal` channel — WAIT docs
        # are visible in the audit trail and engine telemetry, not as signals.
        if final_action in ("LONG", "SHORT", "BUY", "SELL"):
            repeat = self._live_signal_for(symbol, final_action, snapshot)
            if repeat is not None:
                # The same setup is still live: not a new signal, so nothing is sent,
                # saved or pushed -- but it is on the audit trail and in the cycle stats.
                sig_doc["duplicateOf"] = repeat.signal_id
                sig_doc["verdict"] = self.verdicts[symbol] = build_verdict(
                    sig_doc, min_score=self.cfg.MIN_SIGNAL_SCORE, standing=True)
                self.audit.record({"kind": "signal_repeat", "symbol": symbol, "action": final_action,
                                   "activeSignalId": repeat.signal_id, "score": round(score, 1)})
                return sig_doc
            self.recent_signals.appendleft(sig_doc)
            await self.bus.emit("signal", sig_doc)
            if self.db:
                await asyncio.to_thread(self.db.save_signal, sig_doc)  # blocking Mongo write
            try:
                await self.alerts.dispatch_signal(sig_doc)
            except Exception:
                log.exception("alert dispatch failed")
            if stop is not None:  # the levels are what end the signal; without a stop it cannot be tracked
                self.lifecycle.register(ActiveSignal(
                    sig_doc["id"], symbol, final_action, float(stop),
                    float(targets[0]["price"]) if targets else None, sig_doc["timestamp"],
                    sig_doc["riskPct"], float(entry) if entry is not None else None))
            self.audit.record({"kind": "signal", "symbol": symbol, "action": final_action,
                               "score": round(score, 1), "gates": gates["status"]})
        else:
            self.audit.record({"kind": "wait", "symbol": symbol, "score": round(score, 1),
                               "gates": gates["status"],
                               "failures": (gates.get("failures") or [])[:3]})
        return sig_doc

    def _mark_no_data(self, symbols: list[str], reason: str) -> None:
        """Say so for symbols that could not be analysed, instead of leaving them blank."""
        now = int(time.time() * 1000)
        for sym in symbols:
            self.verdicts[sym] = no_data_verdict(sym, reason, now)

    async def _settle_signal(self, symbol: str, snapshot: MarketSnapshot) -> None:
        """Record the result of a live signal whose own stop or target price has reached.

        Calibration, the loss-streak gate and the circuit breaker all learn from closed
        outcomes, and nothing in the product reported any, so they stayed empty. A signal
        carries its own levels, so the engine can tell when it was right or wrong: a stop
        is -1R, a target is the signal's reward-to-risk (see ``Settlement``). Spread,
        slippage and fills are not modelled, so this is the signal's result, not a
        broker's. Expiry, supersession and repeats are not outcomes and record nothing.
        """
        settled: Settlement | None = self.lifecycle.settle(symbol, **self._market_view(snapshot))
        if settled is None:
            return
        sig = settled.signal
        risk = sig.risk_pct if sig.risk_pct is not None else self.cfg.RISK_PCT_PER_TRADE
        record: dict[str, Any] = {"signalId": sig.signal_id, "symbol": symbol,
                                  "outcome": settled.outcome, "source": "auto"}
        if settled.r is not None:
            record["pnlR"] = settled.r
            record["pnlPct"] = round(settled.r * risk, 4)
        await self._store_outcome(record)

    async def _store_outcome(self, record: dict[str, Any]) -> None:
        """Save an auto outcome once and let the learners see it. A failed save is kept in
        memory and retried every cycle (lost only if the process restarts first)."""
        if self.db:
            if "rawScore" not in record:
                stored = await asyncio.to_thread(self.db.get_signal, record["signalId"])
                if stored is not None:
                    record["rawScore"] = (stored.get("consensus") or {}).get("rawScore")
            doc, created = await asyncio.to_thread(self.db.save_outcome, record)
            if doc is None:
                if all(r["signalId"] != record["signalId"] for r in self._pending_outcomes):
                    self._pending_outcomes.append(record)
                log.error("could not record the auto outcome for %s; will retry", record["signalId"])
                return
            if not created:
                return  # reported first by another client; it already counted
        else:
            doc = {**record, "closedAt": datetime.now(UTC)}
        self._outcomes.insert(0, doc)  # newest first, so the gates see it this cycle
        self.record_outcome(record["outcome"], record.get("pnlPct", 0.0))
        self.audit.record({"kind": "outcome_auto", "symbol": record["symbol"], "signalId": record["signalId"],
                           "outcome": record["outcome"], "pnlR": record.get("pnlR")})

    async def _flush_pending_outcomes(self) -> None:
        pending, self._pending_outcomes = self._pending_outcomes, []
        for record in pending:
            await self._store_outcome(record)

    def _market_view(self, snapshot: MarketSnapshot) -> dict[str, Any]:
        """What the lifecycle needs to tell whether a live signal has ended."""
        candles = snapshot.primary().candles
        return {"now_ms": int(time.time() * 1000), "price": candles[-1].close,
                "bars": [(c.time, c.high, c.low) for c in candles],
                "recorded_ids": {o["signalId"] for o in self._outcomes if o.get("signalId")}}

    def _live_signal_for(self, symbol: str, action: str, snapshot: MarketSnapshot) -> ActiveSignal | None:
        """The live signal a new ``action`` on ``symbol`` would repeat, if any."""
        return self.lifecycle.repeat_of(symbol, action, **self._market_view(snapshot))

    def _open_exposure(self, symbol: str) -> list[tuple[str, str, float]]:
        """``(symbol, direction, risk %)`` of the signals live on every other symbol."""
        return [(s.symbol, s.direction,
                 s.risk_pct if s.risk_pct is not None else self.cfg.RISK_PCT_PER_TRADE)
                for s in self.lifecycle.open_signals(excluding=symbol)]

    # ----------------------------------------------------------------- status
    def status(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "lastCycle": self._last_cycle_stats,
            "bootGraceRemainingMs": max(0, round(self._boot_ms + self.cfg.BOOT_GRACE_MS - time.time() * 1000)),
            "circuitBreaker": {"state": self.drawdown.state, "dailyPnl": round(self.drawdown.daily_pnl, 3),
                               "consecLoss": self.drawdown.consec_loss, "tradesToday": self.drawdown.trades_today},
            "auditTail": self.audit.tail(20),
        }
