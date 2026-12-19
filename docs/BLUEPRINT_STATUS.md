# OMNICee — blueprint status & handoff

Living tracker for the production-hardening blueprint (the `omnicee-skill`
phases: reconnaissance → foundation → backend → frontend → testing → hardening).
**Update this file in the same commit as the work.** A new session should read
`AGENTS.md` (rules + layout), then this file (what is done, what is next).

Verify the baseline before changing anything:

```bash
pip install -r requirements.txt -r requirements-dev.txt
ruff check . && python -m pytest -q            # 841 tests at last update
npm --prefix webapp-react ci --include=dev
npm --prefix webapp-react test                 # 102 tests at last update
npm --prefix webapp-react run build
```
CI is ready but NOT active: the token used so far lacked the `workflow` scope, so it
lives at `docs/ci.yml.example`. Activate with
`mkdir -p .github/workflows && git mv docs/ci.yml.example .github/workflows/ci.yml`
(push with a token that has `workflow` scope, or add it via the GitHub web UI).

## Done

| Commit | What | Why it mattered |
|---|---|---|
| 7a4c87b | Restored `api/app.py`, `api/server.py` from a6b520d | 6d7c8f1 imported non-existent classes and deleted the `asgi` object → **every deploy since failed to boot**; Render kept serving a stale build |
| 013c14d | Dashboard auth policy mounted as middleware | Policy was ported from Node but never mounted → **every `/api` route open**, incl. `POST /api/outcomes` and `/api/alerts/test` |
| 013c14d | `GET /api/system-status` + rewritten `orchestrator/diagnostics.py` | Real engine / feed / DB / resource verdict; unknown = `null`, circuit breaker uses real `CLOSED/WARNING/HALF/OPEN` states |
| 013c14d | Startup validator in background, shares the app's DB | Reports config problems without blocking boot or opening a 2nd Mongo pool |
| d995f99 | Frontend repair + System-tab health panel | 6d7c8f1 left Python docstrings in `.js/.jsx` and a Socket.IO-incompatible client |
| (this) | 15 blocking DB/Brevo calls moved off the event loop | Single loop hosts feeds + engine + sockets; one slow login froze live prices for up to 10 s |
| 84167c0+ | Dead `/v1/*` routes, `BRAIN_SHARED_SECRET` and the vendored `.grok/` design-tool dump (4k+ lines of non-product code) removed | Nothing called them; they were attack surface and noise a buyer would have to read past |
| (this) | Email OTP hardened: a code is never emailed unless it was stored (503 instead of a code that cannot verify); rate-limit maps swept; HTML+text Brevo email; readable login errors; end-to-end login test (`tests/test_auth_e2e.py`) | Mongo blips used to produce "code sent" for a code that could never verify; the e2e test covers request -> Brevo -> verify -> session -> logout |
| (this) | Tiered rate limiting (`services/ratelimit.py`): READ 600/min and WRITE 60/min per identity, AUTH 10/min per IP, EA 300/min, 1800/min pre-auth IP flood guard; spoof-resistant client IP | The setting existed but nothing enforced it. One dashboard tab polls ~105 req/min, so the old 120 default would have locked users out; unauthenticated floods could also reach the Mongo session lookup |
| (this) | `/api/v1` institutional API: typed contract (`contracts/api_v1.py`), per-client API keys (hashed, revocable, owner-managed), per-key rate limit, explicit freshness (`live`/`stale`/`no_data`) and `dataAvailable`; see `docs/API_V1.md` | The dashboard routes return untyped Mongo rows and need a login; a bank needs a stable, documented, machine-authenticated contract that never reports missing data as zero or as an empty success |
| (this) | Quote-integrity guard (`feeds/quote_guard.py`) in front of price + candle writes; Yahoo now supplies the quote's own market time; Finnhub no longer maps USOIL to the USO ETF; broken FRED poller removed | Slow daily rates could overwrite a live price and stretch candle highs/lows; a closed market's last close was stamped "now"; an ETF could replace crude oil; FRED raised TypeError on every poll (its `asOf`/`mode` kwargs are not accepted by `on_price`) |
| (this) | Feed resilience: Binance no-tick watchdog, jittered exponential reconnect (`Backoff`, reset on a real tick), Deriv watchdog window reset per connection, crashed feed tasks restarted by `supervise()` | A silent half-open Binance socket never reconnected; Deriv carried the last connection's tick time over and could reconnect-loop; a feed task killed by an unexpected exception stayed dead silently; Binance retried every 3 s forever even with no Binance symbols configured |
| (this) | Weekly market calendar (`services/market_hours.py`): `/api/v1` quotes gain `marketOpen` + `closureExplainsAge`, `/status` gains `symbolsStaleUnexplained` (all additive) | A closed market and a dead feed both read `stale`. A closure now explains a gap only if the feed was alive up to the close; holidays and the daily break are deliberately not modelled |
| (this) | Socket.IO connect gate covered by tests; socket state wired in `lifespan` instead of only inside `start_backend`; refusals use `socketio.exceptions.ConnectionRefusedError` | The gate (same policy as REST: open only with `PUBLIC_DASHBOARD_READ`, else app token or session via the client `auth` payload) already existed but was untested, and in engine-less mode (`DISABLE_ENGINE=1`) every socket was refused as "service starting" because the state it reads was never set. Verified end to end with a real client: no/bad token refused, good token connects and receives `engine_ready: false` |
| (this) | Typed request bodies for every mutating route (`contracts/api_requests.py`); finite-number validation; sanitised 422 handler; EA secret checked as a dependency before the body | **Five shipped defects found while typing the bodies:** (1) `/api/ea/prices` read a `price` field the EA never sends (it sends `bid`/`ask`), so every broker tick was silently dropped with HTTP 200 and `accepted: 0` since the Node port -- the highest-ranked price source never fed in; now the bid/ask mid, as in the Node original; (2) logout 422'd because the dashboard sends no body, so server sessions were never revoked; (3) login errors went out as `{detail}` while the UI reads `{error}`, so the "email delivery failed" hint could never show; (4) `/api/outcomes` saved the outcome and only then validated `pnlPct`, so a rejected request still wrote and a retry duplicated; (5) `NaN`/`inf` passed the `<= 0` balance guard into sizing, and a `NaN` body crashed FastAPI's own 422 response into a 500. EA rows that cannot be read are skipped and counted (`rejected`, `ignored`, `untrackedSymbols`) instead of failing the batch |
| (this) | CI workflow written (`docs/ci.yml.example`, needs activation) | There was none |
| (this) | `DrawdownGuard` weekly window: `weekly_pnl` resets on the ISO-week boundary; the day bucket is now (year, day-of-year); state saved before weekly windows existed (no `week` marker) has its legacy `weeklyPnl` discarded on load | `weekly_pnl` was only ever added to, so it was a lifetime total: once net results since the first trade reached -7% the breaker stayed OPEN forever, and the lock was persisted across restarts. The day key also matched the same day-of-year a year later |
| (this) | `PositionSizer` rounds units DOWN to the lot step and refuses (with a reason) when the budget is below one lot; the 0.25% risk floor can no longer exceed the configured `RISK_PCT_PER_TRADE` | Nearest-lot rounding could fill up to 50% over the risk budget (a $1 budget became $1.50 of risk on BTC) and could return `approved: True` with `positionSize: 0`; a configured 0.1% risk was silently lifted to 0.25% |
| (this) | Candle-store integrity: `CandleStore._valid` requires every field finite and volume (when present) non-negative; `seed` keeps one bar per open time (later row wins, as `append` does); `on_price` rejects `inf` and non-finite bid/ask/change; `_build_snapshot` no longer swallows bad rows | `NaN`/`inf` passed the store's comparisons: an `inf` price became the live quote and opened candles at infinity in every timeframe, and the Monte Carlo / statistical validators read raw store rows, bypassing `Candle`. Overlapping backfill pages left duplicate timestamps that made `Series` raise, killing analysis of that symbol/timeframe each cycle until the duplicate aged out (about 2 years on D1) |
| (this) | `PatternAgent._harmonics` rewritten: alternating zigzag swings, D measured from A in units of XA, direction taken from D (low = buy, high = sell), D must be <= 20 bars old and price still at D | The old code measured `|D-X|/|XA|` (wrong for all four patterns) and set `bullish = A < X` (the sell side). Textbook Gartleys were never detected; the shapes it did accept scored long on a swing HIGH. Tests: 4 patterns x 2 directions, the old inverted geometry, stale / ran-away / broken-through / thin data; mutation-checked |
| (this) | `orchestrator.engine.targets_from_levels`: signals built from pipeline levels now report the pipeline's own take-profit (one target, `closePct` 100, `rr` = its real R:R) | They were replaced with invented 1.5R / 2R / 3R targets closing 130% of the position. The dashboard's TP and `/api/v1` `targets[0].rr` therefore contradicted the signal's own `rr`, and Monte Carlo validated a trade the pipeline never proposed |
| (this) | Removed `time_cycles`, `relative_strength` (no callers anywhere), the dead `warmup` argument of `indicators._nan_head` | Dead code a buyer would have to read past. `time_cycles` is in git history if a time-of-day feature is ever wired in |
| (this) | Gate verdicts explain themselves: `wait_reasons` (orchestrator) adds the gold desk's `blockReasons` to `blockedReasons`; `institutional_gates` rejects a directional signal with no usable R:R and tolerates `rr=None`; gold-desk soft blocks for consecutive losses now carry a reason. 39 table-driven tests for `institutional_gates`, `select_strategy`, `evaluate_gold_desk`, `intermarket_check` | The gold desk could block a signal every other gate approved and the WAIT went out with an empty `blockedReasons` (breaks rule 4). The R:R check was skipped when R:R was 0/None. The four decision functions had no tests at all |
| (this) | `monte_carlo_validate` rewritten: outcomes in R, vectorised, correct return models; thresholds `MC_MIN_WIN_PROB` / `MC_MIN_EXPECTED_R` now actually passed; a skipped simulation carries no ensemble weight | `expectedR` was a fractional price return (a 2R winner = +0.004) compared with +0.3R, so Monte Carlo could never approve: a trade winning 100% of paths was rejected, and MC is a hard veto in the ensemble (weight 20). Also: block bootstrap averaged 5 returns into one step (volatility / sqrt 5, risk understated); GBM subtracted sigma^2/2 from a log-drift; ~1.3s per 1000 sims in a Python loop (now <0.05s) |
| (this) | `walk_forward` sorts outcomes chronologically itself | `db.get_outcomes` is newest-first; the split and the "recent win rate" were reading it as oldest-first, so degradation was detected backwards |
| (this) | **Outcomes are recorded once.** `Database.save_outcome` upserts with `$setOnInsert` on the unique `signalId` and returns `(doc, created)`; `POST /api/outcomes` only touches the circuit breaker when `created`, answers a repeat with `duplicate: true`, and answers a *different* outcome for a recorded signal with 409 | A retry or double-submit overwrote the stored outcome (a recorded WIN could become a LOSS) and ran `engine.record_outcome` again, double-counting losses and able to trip the breaker spuriously |
| (this) | Outcomes now carry what the learners read: `symbol` and `rawScore` copied from the stored signal, `pnlPct` / new optional `pnlR` when the caller sends them. Unknown or expired signals are still recorded, without invented fields | Nothing wrote `symbol`, a score or `pnlR`, so walk-forward's per-symbol filter, the loss-streak gate and the calibrator had no data |
| (this) | **Calibration is wired.** The engine reloads outcomes once per cycle and refits `Calibrator` when they change (`training_pairs`: WIN/LOSS only, scored only); a failed or empty read never discards a fitted calibration. The calibrator is trained and queried on `abs(raw_score)` (directional strength) | `Calibrator.fit` was never called, so `confidence` could not leave `null`. The consensus score is signed (negative = short) but the curve is increasing, so a strong short would have been scored as a weak trade |
| (this) | Gate inputs that were read but never written now come from the outcome snapshot: `symbol_loss_streak` (`consecutive_losses`: win ends it, break-even neither extends nor ends it) and `trades_last_hour` (closed trades in the last hour, same meaning as `trades_today`) | Both gates were permanently inert (always 0) |
| (this) | `walk_forward` ignores outcomes without a finite `pnlR` | Missing `pnlR` was read as 0R, feeding fabricated flat trades into the Sharpe and win-rate maths |
| (this) | Engine DB calls off the event loop: one `get_outcomes` per cycle (was one per symbol per cycle, on the loop) and `save_signal` via `asyncio.to_thread` | Blocking Mongo calls on the loop shared with the feeds and sockets (up to the 8 s server-selection timeout per call when Mongo is down) |
| (this) | **A setup is announced once** (`orchestrator/lifecycle.py`). A signal stays live until price reaches its own stop or target (checked on candle extremes after emission plus the live price), an outcome is recorded for it, an opposite signal supersedes it, or `SIGNAL_MAX_ACTIVE_HOURS` (default 24) passes. While live, a same-direction repeat is not emitted, saved or pushed; it returns `duplicateOf`, is audited as `signal_repeat` and counted as `repeated` in the cycle stats. Live signals are restored from storage after a restart (retried until the store answers) | The engine re-analyses every 45 s with no memory of what it sent, so a standing setup was emitted, saved and pushed again every cycle |
| (this) | **Outcomes can be recorded in the product** (`OutcomesSection`, under *Signals*): fired signals with no result get WIN / LOSS / BE buttons, a required P&L % and an optional R; recorded results are listed with a win rate over decided trades. The form is stricter than the API: WIN must be above 0, LOSS below 0 (0 is break-even), \|P&L\| at most 100%. Failures keep the row and the typed values and say why; a timeout says a retry is safe (the API is idempotent); an `ok:false` reply is treated as a failure, not a success | Nothing recorded outcomes, so calibration, walk-forward and the loss-streak gate stayed empty |
| (this) | `OutcomeRequest` refuses a result that contradicts its sign (LOSS with a positive `pnlPct`/`pnlR`, WIN with a negative one) with a 422, and a WIN/LOSS without `pnlPct` returns a `warning` | A mistyped LOSS with a positive P&L *raised* the running daily total and hid a real loss from the circuit breaker; a missing P&L was silent |
| (this) | Frontend `omniFetch` errors keep `status` and the server `detail` (`lib/http.js`, 409/429 stay `soft`, message unchanged) | A 409 "already recorded as LOSS" reached the user as a bare status code |
| (this) | Frontend test setup: vitest + jsdom + Testing Library, `npm test` (also in `docs/ci.yml.example`); suite runs in `Pacific/Auckland` on purpose so UTC-dependent time handling cannot pass by accident. The API returns `closedAt` without a zone suffix; the UI reads it as UTC | The frontend had no tests; a zone-less timestamp read as local time shows wrong close times outside UTC |
| (this) | **Exposure limits are enforced across live signals.** Before a signal is approved, `CorrelationFilter.check` is given the signals live on *other* symbols (a live signal counts as an open position: it has not reached its stop/target and no outcome is recorded). It refuses on: `MAX_OPEN_SIGNALS` (5), `MAX_CORRELATED_SIGNALS` (2 same-way exposures to correlated symbols, `\|corr\| >= 0.70`), and per-asset-class risk caps (`MAX_CLASS_EXPOSURE_PCT`). A refusal is a risk rejection (`risk_approved = False`), so it reaches the gates and the Bayesian layer, and appears in `blockedReasons` as `exposure: ...` | `CorrelationFilter` was built but never called, so none of these limits existed |
| (this) | `CorrelationFilter` rewritten stateless and table-driven. It had keyed positions by signal id but looked them up by symbol ("already open on this symbol" could never fire) and passed the id, not the symbol, to the correlation lookup, so every correlation was 0 and the compounding check was dead. Its never-fed rolling Pearson was removed: it matched return series by count, not timestamp, which invents conflicts across markets with different hours | Latent bugs that would have made the filter silently useless once wired |
| (this) | `asset_class` classifies crypto by quote-currency suffix (`USDT`/`USDC`), not substring. A signal's `riskPct` is recorded on the signal and restored with it; a restored signal without one counts at `RISK_PCT_PER_TRADE` | `USDCHF` and `USDTRY` were classified CRYPTO, so a forex pair's risk was counted against the crypto cap and missed by the forex cap |
| (this) | The gate failure now carries the real reason: the sizer's (`account balance unknown`, `risk budget ... below the minimum lot`, circuit breaker) or `exposure: ...`, instead of a generic `risk evaluation rejected` | The cause of a risk rejection was not visible anywhere |
| (this) | Variance-ratio and Ljung-Box p-values corrected (`_variance_ratio`, `_ljung_box`, closed-form `_chi2_sf_5`) | On pure noise the variance-ratio "5%" test fired 26% of the time (now 4.9%); Ljung-Box used the wrong distribution (1.8%, now 5.0%) |
| (this) | `bayesian_posterior` reads `LR_FACTORS` instead of retyping its numbers | Two sources of truth for the model. Output identical on all 270 feature combinations (pinned by hash) |
| (this) | **A symbol's loss streak is a cool-off, not a permanent block.** `consecutive_losses(..., since=)` counts only losses closed within `SYMBOL_LOSS_COOLDOWN_HOURS` (default 24); the engine passes it via `_symbol_loss_streak`. An outcome with no usable close time can never lock a symbol | The gate blocks a symbol at 3 losses, but a blocked symbol emits no signals and so can never record the win that ends the streak, and outcomes persist across restarts: the third loss locked the symbol out forever |

## Auth policy (what is open vs. gated)

`services/auth.py::AuthService.requires_credentials`, enforced in `api/app.py::dashboard_auth`.
Fails closed. Open: static dashboard, `/health`, `/docs`,
`/api/auth/*` (login), `/api/ea/*` (EA secret), `/api/telegram-user` (signed
initData), and GETs in `PUBLIC_GET_PATHS` while `PUBLIC_DASHBOARD_READ=true`.
Everything else needs `x-app-token`, an email-session Bearer/`x-session-token`,
or valid Telegram `x-telegram-init-data`. **Adding a route? Decide on purpose:**
a read the dashboard needs anonymously goes in `PUBLIC_GET_PATHS`; anything
else is protected by default. Sessions are cached 60 s (logout evicts at once).

## Open findings (not fixed — in priority order)

1. **Production config crash → silent 502.** `config.py::_production_requirements`
   raises before uvicorn binds `$PORT` if `EA_SECRET` or `MONGODB_URI` is unset.
   Fail-fast is defensible (Render keeps the old deploy), but the symptom is
   opaque. *Owner decision:* keep, or boot degraded and show it on
   `/api/system-status` (EA routes already 503 without the secret; Mongo-less
   means no login).
2. **`VITE_APP_TOKEN` is baked into the browser bundle if set at build time.**
   `render.yaml` does not set it — keep it that way; rely on sessions.
3. **Monoliths.** `webapp-react/src/App.jsx` ≈ 4,000 lines (it has its own
   `omniFetch`; `lib/api.js` is an unused client) and `api/server.py` ≈ 750
   lines. Split incrementally behind tests; do not rewrite.
4. **No frontend tests** (Vitest / Playwright), no load or failure-injection
   tests (feed stops, Mongo down mid-request, malformed AI output).
5. **Async Mongo.** Calls are now off-loop via threads, which is correct but
   uses the default thread pool; revisit (`motor`/`pymongo` async) only if
   profiling shows pool pressure.

6. **No end-to-end approval has been demonstrated.** After the Monte Carlo fix the unit tests
   show a good trade can pass every layer, but 30 synthetic runs (trend / down / range, all
   four timeframes, live tick, session frozen open) all ended WAIT on weak scores and
   disagreeing core agents. Needs a backtest harness on real historical bars before claiming
   the pipeline fires when it should. Until then treat "it can approve" as verified in
   pieces, not as a whole.
7. **`statistical_validate` judgement calls, deliberately left alone:** a *significant*
   counter-trend slope scores neutral (not a fail); Ljung-Box / variance-ratio / runs can
   only pass or stay neutral, never fail; Monte Carlo counts a trade that times out in profit
   as a win; the bootstrap-CI and CUSUM thresholds are unexplained constants. Each changes
   approval rates, so each needs data, not a guess.

8. **`POST /api/outcomes` still accepts a WIN/LOSS with no `pnlPct`.** The dashboard now requires it
   and the API answers such a request with a `warning` (and logs it), but a client that omits it
   still moves only the streak and trade count, not the daily/weekly loss limits. Making it a hard
   422 would break any existing integration, so that is an owner decision.
9. **Drawdown breaker and cash flows.** `peak_balance` only rises and the balance comes from the EA,
    so a withdrawal larger than `MAX_DRAWDOWN_PCT` of the account reads as drawdown and opens the
    breaker, and there is no reset path. Needs an owner decision (explicit reset endpoint, or EA
    cash-flow events) rather than a guess.
10. **Calibration Brier score is in-sample.** `Calibrator.fit` scores the isotonic curve on the same
    data it was fitted to, which flatters it. Report a cross-validated figure before quoting it to a
    buyer.

11. **`webapp-react/src/lib/api.js` is imported by nothing.** The app uses its own `omniFetch` in
    `App.jsx` (API base URL, session reset on 401). `api.js` also carries a stale
    `recordOutcome(signalId, outcome)` that cannot send P&L and a `socket.recordOutcome` for an event
    the server never handles. Delete it or make it the one client; leaving it invites the wrong one.
12. **The Closed-trades UI is verified in jsdom, not a real browser.** Logic and behaviour have 102
    tests; the three-line hook in `SignalsTab` (`App.jsx`) is verified by the build only, and
    `App.jsx` itself has no tests. Click through it once on a real device after deploying.

## Rules learned the hard way (in addition to AGENTS.md)

- Never trust a "passing" run you didn't observe: boot the real server
  (`uvicorn api.app:asgi`) and curl it. That is how the false
  "circuit breaker CLOSED" warning was caught.
- Mutation-check new tests (break the code, watch the test fail).
- Several agents push to `main`: `git fetch` and look at `HEAD..origin/main`
  before pushing; never force-push.
- Never paste a GitHub PAT into chat; use a short-lived fine-grained token and
  revoke it afterwards.

## Rate limiting — how it works and what to verify live

Tiers and keys: `services/ratelimit.py`, wired in `api/app.py::dashboard_auth`.
Identity (READ/WRITE) is derived from the credential that *validated*
(`AuthService.authenticate`), never from headers that merely accompanied it.

**Verify `TRUSTED_PROXY_HOPS` against live traffic.** It is set to 1 (one proxy
appending to `X-Forwarded-For`) but this was not observed on Render. If the real
chain is longer, clients behind the same edge share a bucket (over-limiting,
never a spoofing hole). Check by logging `request.state.client_ip` for a request
from a known address and adjust `TRUSTED_PROXY_HOPS`.

Before this change the OTP per-IP cap (20/hour in `AuthService.request_otp`) was
fed `request.client.host`. Behind a reverse proxy that is normally the proxy's
address, which would make that cap global rather than per user. It now receives
the resolved client IP. (Inferred from uvicorn's default `--forwarded-allow-ips`,
not observed live.)

## /api/v1 — known limits (be honest with a buyer)

* Key creation/verification was tested against an in-memory store, **not a live
  MongoDB**. First step after deploy: create a key via `/api/admin/api-keys`,
  call `/api/v1/status` with it, then revoke it.
* Signals live in Mongo with a TTL (`signal_ttl_days`), so `/signals` is a recent
  window, not an archive. A track-record/backtest endpoint needs a longer-lived store.
* Polling API only. A push stream (WebSocket/SSE per key) is not built.
* `confidence` stays `null` until the calibrator has enough closed outcomes.

## Price integrity — what is and is not guaranteed

Guaranteed (tested): a tick never becomes the price or enters a candle if (1) its
own market time is older than 5 min or in the future, (2) it comes from a
reference-rate source while a live quote is under 2 min old, or (3) the price
source *changes* and the new price disagrees with the fresh incumbent by more than
the asset tolerance (FX/metals 0.5 %, crypto/oil/ETF 1.5 %). Rejections are counted
per symbol/source/reason in `/api/health` -> `quoteGuard`.

Not guaranteed (be upfront with a buyer):
* TradingView, ExchangeRate and Frankfurter report *arrival* time, not market
  time, so on a closed market their last value can still look fresh. The weekly
  calendar now labels the weekend, but it does not stop these sources writing a
  price while closed (UUP/US-hours and holidays are not covered).
* Same-source single-tick outliers are deliberately not filtered (a real flash
  move must not be suppressed).
* None of this has been observed against the real providers: the build
  environment cannot reach them. First check after deploy: `/api/health` ->
  `quoteGuard.detail` should be small, and `/api/v1/market` mostly `live`.

## Feed resilience — notes
* Binance restricts some regions. If the host's region is blocked, the Binance feed
  will back off (up to 60 s between tries) and BTC/ETH come from Deriv/Yahoo instead.
  Check `/api/health` -> `feeds` after deploy; this was not observed live.
* Finnhub has no no-tick watchdog on purpose: equities legitimately go silent
  outside US hours and silence there is not evidence of a dead socket.

## EA bridge -- what to know
* `/api/ea/prices` price = bid/ask mid (bid alone if no ask; crossed quotes refused). The EA's
  `timestamp` is the *send* time, not the tick's market time, so it is ignored: it is not evidence of
  freshness and a skewed terminal clock must not be able to reject the top-ranked source.
* Consequence: on a closed market the EA keeps sending the broker's last bid stamped "now", which
  looks fresh. `/api/v1` `marketOpen` reflects the calendar, but the price is not suppressed. The EA
  could send `SymbolInfoInteger(SYMBOL_TIME)` to fix this properly (not done: needs an EA rebuild).
* Symbols not in `SYMBOLS` are refused and listed in `untrackedSymbols`. A `SYMBOLS` typo on Render
  therefore shows up here as well as in the feed health.
* After deploy, POST one real tick batch and confirm `accepted` > 0, then `/api/market` shows
  `source: mt5_ea`. Not observed against a live terminal from the build environment.


## Added in feat/backtest-outcomes-verdicts
- **Backtest** (`backtest/`): replays the pipeline on historical bars with costs, next-bar fills and a
  stop-wins tie rule; reports R-multiples, an unseen-data split and a bootstrap range. Not yet run on real
  data (no market data was reachable from the build environment). Covers the pipeline and score threshold,
  not the later engine layers.
- **Automatic outcomes**: a live signal that reaches its own stop (-1R) or target (its reward-to-risk) is
  recorded once as a closed trade (`source: "auto"`), feeding calibration, the loss-streak gate and the
  circuit breaker. Fills, spread and slippage are not modelled; failed saves are retried while the process runs.
- **Verdicts**: every configured symbol gets a lean / gap / what-is-missing answer each cycle
  (`/api/verdicts`, `/api/v1/verdicts`, and the dashboard's opportunity text).
- **Bug fixed**: the desk score was `50 + raw*50`, so a SHORT scored at most 50 and could never pass the
  75 score gate; it is now conviction (`50 + |raw|*50`). Live behaviour changes: SHORTs can now be approved.
- Render plan left at `free` (always-on needs `starter`; comment added in `render.yaml`).
