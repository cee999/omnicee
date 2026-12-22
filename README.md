# OMNICEE

**A trading desk in a web app: it reads the markets, tells you what it sees in plain English, and shows you how much of that is actually proven.**

Live: [omnicee.onrender.com](https://omnicee.onrender.com) · Built by **James Yelbert**

OMNICEE watches forex, gold, oil and crypto around the clock. It collects prices and news, runs a team of analysis models over the charts, applies hard risk rules, and presents the result on a phone-first dashboard that also works as a desktop terminal.

> **Decision support, not financial advice.** Nothing here guarantees a profit, and no trading system can. Markets are risky. Paper-trade before using real money.

---

## What you see

| Tab | What it is for |
|-----|----------------|
| **Home** | The day at a glance: a live price strip, the scanner's best setups, one line per market, system health and what is coming up. |
| **Scanner** | Reads every chart on four timeframes for eight setups (trend pullback, range breakout, level rejection, volatility squeeze, exhaustion reversal, liquidity sweep, break and retest, RSI divergence). Each idea shows entry, stop and targets, a grade from A to D, and how that exact setup performed on past data. It also keeps a live record of its own calls. |
| **Markets** | How the markets relate right now: a correlation grid you can tap to read, dollar strength, how stretched each market is, and warnings when two ideas are really the same bet. |
| **Edge** | The honesty check. Every setup on every market and timeframe is tested, and only those that survive a multiple-testing correction and are positive in both halves of their history count as proven. Most apparent winners are luck, and this tab says so. |
| **Signals** | The engine's formal signals with the full breakdown: which models agreed, which risk gates passed, and the recorded outcomes. |
| **News** | A live wire of forex, crypto and central-bank headlines from 15 sources, tagged by market and impact, with a breaking strip and per-market headline counts. |

It installs like an app (**Add to Home Screen** on a phone, the install icon in Chrome or Edge on desktop) and every screen is built to fit from a 320px phone to a wide desktop.

---

## Principles

These are enforced in code and in tests. They are what make the numbers worth trusting.

1. **Never fabricate a number.** Unknown means empty. There is no placeholder price, no carried-forward value, no made-up default.
2. **Confidence is calibrated or absent.** A raw score is not a probability. It is only shown as one after enough real outcomes support it.
3. **Risk gates are final.** No model can override them, and they always state the reason when they block.
4. **Silence is never an output.** Every analysis returns either a signal or the exact reasons there is none. "Nothing fired" and "something broke" never look the same.
5. **Evidence carries its uncertainty.** Past results come with a 95% range, a baseline to compare against, and a luck test. Overlapping signals mean the true sample is smaller than the count shown.
6. **No look-ahead.** A signal at bar *i* may only use bars up to *i*. The same function that flags a live setup is replayed over history, and a property test enforces it.

The full rules for contributors are in [`AGENTS.md`](AGENTS.md).

---

## How a signal is made

```
prices + candles ──► regime (trend / range / squeeze) ──► 8 analysis models
                                                              │
                                  weighted vote, calibration ◄┘
                                                              │
                          risk gates: session, drawdown, correlation, price freshness
                                                              │
                      approved signal ──► database ──► app · push · Telegram · MT5
                                                              │
                              closed outcomes ──► learning and calibration
```

The eight models are SMC structure, multi-timeframe, microstructure, fractal, momentum, volume and open interest, sentiment, and candle patterns. A model that crashes or times out is excluded from the vote and reported, never counted as neutral.

The **Scanner** is a separate, fully deterministic chart reader. Every setup uses one trade definition both live and in its historical study, so the statistics describe exactly the trade shown on the card: entry at the signal close, stop 1.5 ATR away, target 1.5R, abandoned after 24 bars. If stop and target fall inside one bar, the stop is assumed hit first.

---

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│ webapp-react (Vite + React)  ·  phone-first, installable PWA  │
└───────────────────────────────┬──────────────────────────────┘
                                │ REST + Socket.IO
┌───────────────────────────────▼──────────────────────────────┐
│ api.app:asgi  ·  one Python service (FastAPI + python-socketio)│
│   api/            REST routes, auth, static UI, EA bridge      │
│   orchestrator/   engine loop: feeds → agents → risk → signals │
│   scanner/        chart reader, event studies, Edge report     │
└───────┬───────────────────┬───────────────────────┬──────────┘
        ▼                   ▼                       ▼
  MongoDB Atlas     MT5 OmniceeEA.mq5       Market data and news
  signals, users,   live broker prices,     Kraken, Yahoo, Twelve Data,
  outcomes          balance, approved       Finnhub, TradingView, RSS
                    trades
```

One backend, one process. The Node runtime was retired; everything is Python modules at the repo root.

```
agents/        the 8 analysis models; base.py isolates failures, registry.py wires them
analytics/     Markets tab: correlation, dollar strength, market temperature
api/           FastAPI + Socket.IO (single ASGI app)
backtest/      historical replay of the signal pipeline, with costs
contracts/     the data shapes that cross the API boundary
engines/       stop/target, trap, compression and cycle engines
ensemble/      voting, calibration, Monte Carlo / Bayesian / walk-forward checks
features/      indicators, market structure, two-axis regime classifier
feeds/         live prices, candle history backfill, news wire, calendar, COT
orchestrator/  the live engine loop, audit trail, opportunity ranker
risk/          deterministic gates, position sizing, session and drawdown rules
scanner/       chart reading, setup studies, Edge Lab statistics
services/      database, auth, alerts, event bus, crash cache
mt5/           MetaTrader 5 Expert Advisor
webapp-react/  the app
tests/         pytest suite
docs/          API, go-live checklist, design system
```

---

## Where the data comes from

| Data | Sources | Notes |
|------|---------|-------|
| **Live prices** | MT5 EA (preferred, broker-true bid/ask), Finnhub, Yahoo, TradingView quotes, others as fallbacks | A price older than 90 s blocks analysis. Each price carries its server timestamp, and the UI marks stale ones. |
| **Candle history** | Kraken then Yahoo (crypto); Yahoo then Twelve Data (forex, gold, oil) | Refilled at start and topped up, so charts and models do not wait days for live ticks. Incomplete rows are dropped, never patched. |
| **News** | FXStreet, InvestingLive, Investing.com, CoinDesk, Cointelegraph, Decrypt, Federal Reserve, ECB, plus Google News searches per market | Merged, de-duplicated and tagged. If a source is down the rest still show, and the app says how many are reachable. |
| **Calendar, positioning** | Financial Modeling Prep (calendar, needs `FMP_API_KEY`), CFTC COT, Myfxbook | Shown when the source answers. |

Binance and Deriv sockets are refused from some hosts, including Render (HTTP 451 and 530). The system works without them. Set `DISABLE_DERIV` to stop retries. **The free public sources are fine for development and demos. A paid or commercial deployment should use licensed market data.**

---

## Quick start (local)

```bash
git clone https://github.com/cee999/omnicee.git
cd omnicee
cp .env.example .env              # for local use the defaults are enough to start

python -m venv .venv
.venv/bin/pip install -r requirements.txt           # Windows: .venv\Scripts\pip
npm --prefix webapp-react install
npm --prefix webapp-react run build

.venv/bin/python -m uvicorn api.app:asgi --port 8000   # run from the repo root
# open http://localhost:8000
```

For a hot-reloading frontend run `npm --prefix webapp-react run dev`; it proxies `/api` and `/socket.io` to port 8000.

### Tests

```bash
pip install -r requirements-dev.txt
NODE_ENV=test python -m pytest tests -q          # backend (Windows: set NODE_ENV=test&& ...)
ruff check .                                     # lint
npm --prefix webapp-react test                   # frontend
```

`NODE_ENV=test` keeps the live engine from starting. Run both suites before every push.

---

## Deploying (Render)

Use the Blueprint in [`render.yaml`](render.yaml), or create a Web Service by hand:

| Setting | Value |
|---------|-------|
| Build | `pip install --no-cache-dir -r requirements.txt && npm --prefix webapp-react install --include=dev && npm --prefix webapp-react run build` |
| Start | `uvicorn api.app:asgi --host 0.0.0.0 --port $PORT --workers 1` |
| Health check | `GET /health` (also reports the deployed commit) |

The app footer shows `build <commit>` so you can tell which version a device is running.

> **Free plan:** Render's free tier sleeps when idle and takes up to a minute to wake. For demos or real use switch the service to a paid plan (`plan: starter` in `render.yaml`) so it stays on.

### Environment variables

Everything is validated once at start-up in [`config.py`](config.py); [`.env.example`](.env.example) lists them all.

**Required in production**

| Variable | Purpose |
|----------|---------|
| `MONGODB_URI` | MongoDB Atlas connection string |
| `EA_SECRET` | Shared secret for the MT5 EA routes (without it those routes may be open) |
| `SYMBOLS` | Comma list, e.g. `BTCUSDT,ETHUSDT,XAUUSD,USOIL,UUP,EURUSD,GBPUSD,USDJPY` |
| `OTP_PEPPER` | Secret used to hash login codes (must not be the dev default when email login is on) |

**Login.** Email one-time codes (10 minutes), then a session of about 30 days on that device. `EMAIL_AUTH_REQUIRED` is on by default. Send mail with `BREVO_API_KEY` and `EMAIL_FROM` (a valid address such as `OMNICEE <noreply@yourdomain.com>`, no extra quotes), or with SMTP (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`). `APP_ACCESS_TOKEN` is an alternative API token.

**Optional data keys:** `FINNHUB_API_KEY`, `FMP_API_KEY`, `ALPHA_VANTAGE_API_KEY`, `TWELVE_DATA_API_KEY`.

**Alerts:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_IDS`; web push is built in.

**Risk and quality:** `MIN_SIGNAL_SCORE` (default 75), `RISK_PCT_PER_TRADE`, `MAX_DAILY_LOSS_PCT`, `MAX_DRAWDOWN_PCT`, `MAX_OPEN_SIGNALS` (default 5), `MAX_CORRELATED_SIGNALS` (default 2), `SIGNAL_MAX_ACTIVE_HOURS` (default 24), `MAX_PRICE_AGE_MS` (default 90000).

**Switches:** `DISABLE_ENGINE` (stateless API only), `DISABLE_SCANNER`, `DISABLE_HISTORY`, `DISABLE_DERIV`, `DISABLE_KRAKEN`, `DISABLE_YAHOO_QUOTES`, `DISABLE_TWELVE_DATA`, `DISABLE_TRADINGVIEW`.

More detail: [`DEPLOY.md`](DEPLOY.md) and [`docs/GO_LIVE.md`](docs/GO_LIVE.md).

---

## MetaTrader 5 bridge

[`mt5/OmniceeEA.mq5`](mt5/OmniceeEA.mq5) connects a broker account to the server.

1. Copy it into `MQL5/Experts` and compile.
2. In **Tools → Options → Expert Advisors**, allow WebRequest for your server URL.
3. Attach it to **one** chart and set `InpServerURL` (your public HTTPS address) and `InpEASecret` (the same value as `EA_SECRET`).

It pushes bid/ask and balance, and polls **approved** signals only (`/api/ea/prices`, `/api/ea/balance`, `/api/ea/signals`). Broker symbol suffixes are mapped in `MapSymbol()`, so adjust it if your broker names differ. `UUP` is shown as **DXY** in the UI.

---

## API

The dashboard talks to `/api/*` after login. Useful routes:

| Route | Returns |
|-------|---------|
| `GET /health` | Status and deployed commit |
| `GET /api/market` | Latest price per market, with server tick time |
| `GET /api/scanner` · `/api/scanner/{symbol}` | Setups, confluence per market, live record · one market's detail |
| `GET /api/edge` | Edge Lab: per-setup evidence with false-discovery control |
| `GET /api/market-map` | Correlation, dollar strength, market temperature |
| `GET /api/news` | The news wire, with source health |
| `GET /api/signals` · `/api/outcomes` · `/api/stats` | Engine signals, recorded results, summary statistics |
| `GET /api/candles` | Candle history for one market and timeframe |
| `GET /api/history-status` | What candle history is loaded and from where |

Read-only, key-authenticated access for partners is under **`/api/v1`**, documented in [`docs/API_V1.md`](docs/API_V1.md). Interactive schema at `/openapi.json`.

---

## Backtesting

[`backtest/`](backtest/) replays the signal pipeline on historical bars, paying spread and slippage, filling on the next bar's open, and reporting results in R-multiples with a held-out section. It calls a result **NOT PROVEN** under 30 trades or whenever the 95% range includes zero. See [`backtest/README.md`](backtest/README.md).

---

## Security

- Never commit `.env`, `EA_SECRET` or API keys. Revoke any key or token you have ever pasted into a chat or an issue.
- The server sets a strict content-security policy: scripts load only from the app itself and TradingView's embed.
- News links are opened only if they are `http(s)`; feed XML is parsed with entity expansion disabled.
- Use `EMAIL_AUTH_REQUIRED=true` (the default) whenever the URL is shared.

---

## Known limits

- Free hosting sleeps when idle (see Deploying).
- Free public data is not licensed for commercial redistribution.
- Edge Lab counts overlapping signals as separate trades, so borderline results are weaker than they appear.
- Correlation and "temperature" describe the recent past and change quickly.
- Past performance, however carefully measured, does not predict the future.

---

## Contributing

Several AI agents and people work in this repo. Read [`AGENTS.md`](AGENTS.md) first: it holds the rules, the layout and the mistakes already made once. Run the tests before pushing, and do not delete working code just because a rewrite looks tidier.

Further docs: [`docs/DESIGN_SYSTEM.md`](docs/DESIGN_SYSTEM.md) · [`docs/BLUEPRINT_STATUS.md`](docs/BLUEPRINT_STATUS.md) · [`docs/API_V1.md`](docs/API_V1.md)
