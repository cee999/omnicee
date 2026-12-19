# Going live: live data, hosting and capacity

What has to be true for OMNICEE to run on real market data, what was measured
under load, and what has **not** been verified. Read the last section before
quoting any number to a buyer.

## 1. Live data: what feeds the system

| Source | Needs | Role |
|---|---|---|
| **MT5 EA** (`mt5/OmniceeEA.mq5`) | `EA_SECRET`, WebRequest URL allowed in MT5 | Broker bid/ask via `POST /api/ea/prices`. Highest priority: it overrides every other source. Also syncs balance (`/api/ea/balance`) and polls approved signals. |
| Binance WS, Deriv WS, Yahoo quotes, TradingView, ExchangeRate, Frankfurter, Treasury | Outbound internet only (no key) | Fallback prices and candle history when the EA is offline. |
| Finnhub, FMP, Alpha Vantage, Twelve Data, Tiingo, FRED, ... | Optional API keys (`FINNHUB_API_KEY`, ...) | Extra sources and macro data. Not required to boot. Startup lists which are missing as warnings. |
| Yahoo news, COT, Myfxbook, CoinGecko, Fear & Greed | Internet (Myfxbook needs login) | Context panels and sentiment. |

Without the EA the system still runs on the keyless feeds. With the EA, prices
are broker-grade. The README states this: prefer the EA, fall back otherwise.

## 2. Go-live checklist

Environment (Render dashboard or systemd):

- [ ] `NODE_ENV=production`
- [ ] `MONGODB_URI` (MongoDB Atlas). Required; production refuses to boot without it.
- [ ] `EA_SECRET` (long random string, same value in the EA). Required.
- [ ] `OTP_PEPPER` (private random value) and `BREVO_API_KEY` + a **verified** sender in `EMAIL_FROM`. See [DEPLOY.md](../DEPLOY.md).
- [ ] `ALLOW_DEV_OTP=false`, `PUBLIC_DASHBOARD_READ=false` (the defaults).
- [ ] Optional: `FINNHUB_API_KEY` (free tier) for a second price source.

Hosting:

- [ ] **Use an always-on paid plan.** `render.yaml` currently says `plan: free`. A free web service
      sleeps after inactivity, which stops the feeds and the analysis engine and makes the first
      request after a nap slow. A signal product must not sleep.
- [ ] Keep `region: singapore` (or another non-US region): Binance returns HTTP 451 to US IPs.
- [ ] Atlas network access must allow the host's outbound IPs.

MT5 EA:

- [ ] In MT5: *Tools -> Options -> Expert Advisors -> Allow WebRequest*, add the service URL.
- [ ] EA inputs: `InpServerURL` = deployed URL, `InpEASecret` = `EA_SECRET`.
- [ ] Symbol names must match the tracked symbols (`SYMBOLS`). The response of `POST /api/ea/prices`
      lists `untrackedSymbols`; any entry there means a name mismatch to fix in `SYMBOLS` or the EA.
- [ ] Run on a **demo account first**. This is decision support, not a guarantee of profit.

Verify after deploy (in this order):

1. `GET /health` returns `ok`.
2. Sign in; `GET /api/system-status` shows feeds connected (not "N of N disconnected").
3. EA running: `/api/ea/prices` returns `accepted > 0`; `/api/market` shows source `mt5_ea`.
4. After the ~60 s boot grace, `GET /api/engine` shows `lastCycle` and `/api/audit-trail` has entries
   (a signal, or stated reasons for waiting; silence means something is broken).

## 3. Load testing

Reproducible with the included harness (`scripts/loadtest.py`):

```bash
LOADTEST_LIMITER=off python scripts/loadtest.py server      # terminal 1
python scripts/loadtest.py run --duration 40 --clients 300 --sockets 100 --tick-batches-per-s 20
```

The server mode needs no internet and no MongoDB (in-memory Mongo, captured login email, synthetic
candle history). Prices arrive through the real EA route, and the real analysis engine runs.

**Finding fixed: uncached news.** Every `/api/news` call (and every engine cycle) made 22 separate Yahoo
requests. Under 300 dashboard users that is thousands of upstream calls per minute (rate-limit or ban risk,
high CPU, memory growth). `feeds/news.py` now caches results (2 min), shares one fetch between concurrent
callers, serves the last good result if Yahoo fails, bounds the cache, and URL-encodes the user-supplied
`symbol`. Tests: `tests/test_news_cache.py`.

Same load (300 dashboard users, 100 Socket.IO clients, 20 EA batches/s = 160 ticks/s, engine analysing every 5 s):

| | Before fix | After fix |
|---|---|---|
| Dashboard throughput | 36 req/s | ~145 req/s (rig-limited) |
| Dashboard median latency | 7.5 s | 0.55 s |
| Server memory growth in 40 s | +190 MB | +30 MB |
| 5xx / exceptions / timeouts | 0 | 0 |
| Sockets connected | 100/100 | 100/100 |

Server CPU cost measured at **~1.5 ms per request** (about 670 requests per CPU-second, i.e. roughly one
dedicated core per ~600 req/s of dashboard traffic, before websocket fan-out). 300 users polling about
once a second is about half a core. The analysis engine completed full 8-symbol cycles in ~1.2 s on average
with 0 errors.

## 4. What this does NOT prove

- **One shared core.** The server and the load generator shared one vCPU (server ~22% of it, generator ~76%),
  so latency percentiles above are inflated by the rig. Use the CPU-per-request figure, not the p95, to size hardware.
- **Not real Mongo.** An in-memory database is much faster than a network round trip to Atlas. Re-run on the real stack.
- **Not real feeds.** The sandbox had no market-data internet access; feed connections, reconnects and
  vendor rate limits were not exercised. Deploy with Finnhub/EA and watch `/api/system-status` for a day.
- **Short runs.** 40-second bursts, not a multi-day soak. Memory was stable in that window only.
- **Synthetic data.** On random-walk prices the engine correctly waits with stated reasons. That shows the gates are
  not firing on noise; it says nothing about whether the strategy has an edge. That needs a backtest on real history.
- **Security.** No penetration test or dependency audit has been run.
