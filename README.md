# OMNICEE

**Market intelligence and signal engine for forex, gold, oil, the dollar index and crypto.**

[omnicee.onrender.com](https://omnicee.onrender.com) · Built by **James Yelbert**

OMNICEE turns live prices, candles, news and positioning data into trade decisions that can be traced and checked. Every approved signal carries its entry, stop, targets, model votes and risk checks. When there is no trade, the system states what is blocking it.

## Why it matters

- **One desk.** Charts, setups, news, correlations, risk and outcomes sit in one app, on phone or desktop.
- **Explainable.** Each decision shows which models agreed, which gates passed and why.
- **Disciplined.** Deterministic risk gates have the final say over every model.
- **Measured.** Setups are tested against history and the system's own calls are tracked to their result.
- **Connected.** Signals reach the app, web push and Telegram, and MetaTrader 5 supplies broker prices.

## The core

```
prices, candles, news, calendar, positioning
        │
        ▼
regime (trend and volatility) ─► 8 analysis models ─► weighted consensus
                                                          │
                      validation: Monte Carlo, Bayesian, statistical, walk-forward
                                                          │
                      risk gates: score, reward to risk, session, drawdown, exposure
                                                          │
                          approved signal ─► app, push, Telegram
                                                          │
                          recorded outcomes ─► learning and calibration
```

**Analysis models.** Smart-money structure, multi-timeframe, microstructure, fractal, momentum, volume and open interest, sentiment, and candle patterns. A model that fails or times out is excluded from the vote and reported.

**Scanner.** A deterministic chart reader for trend pullback, range breakout, level rejection, volatility squeeze, exhaustion reversal, liquidity sweep, break and retest, and RSI divergence. Each setup has a grade, entry, stop, targets and its historical record. Scanner setups are chart patterns, separate from engine-approved signals.

**Edge Lab.** Tests each setup by market and timeframe, with a correction for multiple testing and a consistency check across both halves of the history.

**Risk engine.** Position sizing, daily loss and drawdown limits, loss-streak protection, correlated-exposure limits and stale-price blocking.

## Design guarantees

1. Unknown values stay empty. Prices and figures are never filled in.
2. A score is shown as a probability only after calibration on recorded outcomes.
3. Risk gates cannot be overridden by any model.
4. A market with no signal reports its reasons.
5. Live setups and their historical studies use one trade definition: entry at signal close, stop 1.5 ATR, target 1.5R, 24-bar limit, stop assumed first if both fall in one bar.
6. Signals use only data available at the time, with no look-ahead.

## The app

| Tab | Purpose |
|-----|---------|
| Home | Prices, best setups, market status and system health |
| Scanner | Setups ordered by time, with charts and market bias |
| Markets | Correlation, dollar strength and market temperature |
| Edge | Statistical evidence for each setup |
| Signals | Market watch, approved signals and outcomes |
| News | Headlines tagged by market and impact |

## MetaTrader 5 bridge

[`mt5/OmniceeEA.mq5`](mt5/OmniceeEA.mq5) feeds broker prices and account balance to the server. It also contains order execution with a stop loss, take profit, a 1% risk limit and duplicate protection. **Automated execution is not yet active:** the server's signal format still has to be connected to the add-on and tested on a demo account.

To install: copy it to `MQL5/Experts`, compile, allow WebRequest for your server URL, attach it to one chart, and set `InpServerURL` and `InpEASecret` (matching `EA_SECRET`). Adjust `MapSymbol()` to your broker's symbol names.

## Architecture

A React and Vite installable web app talks over REST and Socket.IO to a single Python service (FastAPI), with MongoDB for persistence.

| Folder | Contents |
|--------|----------|
| `agents/`, `ensemble/` | Analysis models, voting, calibration, validation |
| `orchestrator/`, `engines/`, `risk/` | Live engine, stops and targets, risk rules |
| `scanner/`, `analytics/`, `backtest/` | Setups, market analytics, historical replay |
| `feeds/`, `features/` | Data ingestion, indicators, regime detection |
| `api/`, `services/`, `contracts/` | API, authentication, alerts, data shapes |
| `webapp-react/`, `mt5/` | Web app and MetaTrader 5 bridge |

**Data.** Prices from MT5, Finnhub, Yahoo and TradingView with fallbacks. History from Kraken, Yahoo and Twelve Data. Gold is spot (XAUUSD) and its history needs `TWELVE_DATA_API_KEY`. Oil history follows WTI futures. The dollar is tracked through the UUP fund, not the DXY index. News, calendar and positioning from publisher feeds, Financial Modeling Prep, CFTC and Myfxbook. Check each provider's terms for commercial use.

## Run locally

```bash
git clone https://github.com/cee999/omnicee.git
cd omnicee
cp .env.example .env
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt      # Windows: .venv\Scripts\pip
npm --prefix webapp-react install
npm --prefix webapp-react run build
.venv/bin/python -m uvicorn api.app:asgi --port 8000
```

Tests: `NODE_ENV=test python -m pytest tests -q`, `ruff check .` and `npm --prefix webapp-react test`.

## Deploy and configure

Deploy with the Render blueprint in [`render.yaml`](render.yaml). Use an always-on plan for round-the-clock monitoring. All settings are listed in [`.env.example`](.env.example).

For production set `MONGODB_URI`, `EA_SECRET`, `OTP_PEPPER`, `SYMBOLS` and an email provider (`BREVO_API_KEY` with `EMAIL_FROM`, or SMTP) for one-time login codes. Keep `EMAIL_AUTH_REQUIRED=true`, and never commit keys.

## Documentation

[Deployment](DEPLOY.md) · [Go-live checklist](docs/GO_LIVE.md) · [Partner API](docs/API_V1.md) · [Backtesting](backtest/README.md) · [Design system](docs/DESIGN_SYSTEM.md) · [Contributor guide](AGENTS.md)

---

OMNICEE is decision-support software, not financial advice. Trading carries a risk of loss, and past results do not guarantee future ones.
