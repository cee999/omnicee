# OMNICee — blueprint status & handoff

Living tracker for the production-hardening blueprint (the `omnicee-skill`
phases: reconnaissance → foundation → backend → frontend → testing → hardening).
**Update this file in the same commit as the work.** A new session should read
`AGENTS.md` (rules + layout), then this file (what is done, what is next).

Verify the baseline before changing anything:

```bash
pip install -r requirements.txt -r requirements-dev.txt
ruff check . && python -m pytest -q            # 356 tests at last update
npm --prefix webapp-react ci --include=dev && npm --prefix webapp-react run build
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
| (this) | Tiered rate limiting (`services/ratelimit.py`): READ 600/min and WRITE 60/min per identity, AUTH 10/min per IP, EA 300/min, 1800/min pre-auth IP flood guard; spoof-resistant client IP | The setting existed but nothing enforced it. One dashboard tab polls ~105 req/min, so the old 120 default would have locked users out; unauthenticated floods could also reach the Mongo session lookup |
| (this) | `/api/v1` institutional API: typed contract (`contracts/api_v1.py`), per-client API keys (hashed, revocable, owner-managed), per-key rate limit, explicit freshness (`live`/`stale`/`no_data`) and `dataAvailable`; see `docs/API_V1.md` | The dashboard routes return untyped Mongo rows and need a login; a bank needs a stable, documented, machine-authenticated contract that never reports missing data as zero or as an empty success |
| (this) | Quote-integrity guard (`feeds/quote_guard.py`) in front of price + candle writes; Yahoo now supplies the quote's own market time; Finnhub no longer maps USOIL to the USO ETF; broken FRED poller removed | Slow daily rates could overwrite a live price and stretch candle highs/lows; a closed market's last close was stamped "now"; an ETF could replace crude oil; FRED raised TypeError on every poll (its `asOf`/`mode` kwargs are not accepted by `on_price`) |
| (this) | Feed resilience: Binance no-tick watchdog, jittered exponential reconnect (`Backoff`, reset on a real tick), Deriv watchdog window reset per connection, crashed feed tasks restarted by `supervise()` | A silent half-open Binance socket never reconnected; Deriv carried the last connection's tick time over and could reconnect-loop; a feed task killed by an unexpected exception stayed dead silently; Binance retried every 3 s forever even with no Binance symbols configured |
| (this) | Weekly market calendar (`services/market_hours.py`): `/api/v1` quotes gain `marketOpen` + `closureExplainsAge`, `/status` gains `symbolsStaleUnexplained` (all additive) | A closed market and a dead feed both read `stale`. A closure now explains a gap only if the feed was alive up to the close; holidays and the daily break are deliberately not modelled |
| (this) | Socket.IO connect gate covered by tests; socket state wired in `lifespan` instead of only inside `start_backend`; refusals use `socketio.exceptions.ConnectionRefusedError` | The gate (same policy as REST: open only with `PUBLIC_DASHBOARD_READ`, else app token or session via the client `auth` payload) already existed but was untested, and in engine-less mode (`DISABLE_ENGINE=1`) every socket was refused as "service starting" because the state it reads was never set. Verified end to end with a real client: no/bad token refused, good token connects and receives `engine_ready: false` |
| (this) | CI workflow written (`docs/ci.yml.example`, needs activation) | There was none |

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
3. **Untyped request bodies.** Most POST routes take `body: dict[str, Any]`.
   Replace with pydantic models (blueprint §10) so `/openapi.json` is a real
   contract; generate frontend types from it (§28).
4. **Monoliths.** `webapp-react/src/App.jsx` ≈ 4,000 lines (it has its own
   `omniFetch`; `lib/api.js` is an unused client) and `api/server.py` ≈ 750
   lines. Split incrementally behind tests; do not rewrite.
5. **No frontend tests** (Vitest / Playwright), no load or failure-injection
   tests (feed stops, Mongo down mid-request, malformed AI output).
6. **Async Mongo.** Calls are now off-loop via threads, which is correct but
   uses the default thread pool; revisit (`motor`/`pymongo` async) only if
   profiling shows pool pressure.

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
