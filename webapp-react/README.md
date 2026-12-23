# OMNICEE dashboard (React + Vite)

The web app served by the Python backend: Home, Scanner, Markets, Edge, Signals and News.

## How the dashboard gets its data

- Socket.IO pushes price ticks (applied in batches) and new signals.
- REST polling backs it up, each feed on its own loop, paused while the tab is hidden:
  `/api/market` 5 s, `/api/verdicts` 10 s, `/api/signals` 15 s, and `/api/health`,
  `/api/stats`, `/api/desk-brief`, `/api/calendar`, `/health` every 30 s.
- Home and the Signals market watch both read `/api/verdicts`, so their scores and
  buy/sell leans always agree.

## Running it

```bash
npm ci
npm run dev     # http://localhost:5173, proxies the API to :8000
npm test
npm run build   # dist/, served by the backend
```

Start the backend from the repository root (see the root README).

## Design

Home is a ledger of markets: each row has the engine's score (0 to 100) with a line at the score
it needs, a verdict, a buy/sell lean, and the reason in plain language (`src/lib/explain.js`;
unknown reasons are shown as-is). Within 10 points of the line a row reads "Getting close".
Colour tokens are CSS variables in `ThemeStyle` (`src/App.jsx`).
