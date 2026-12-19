# Omnicee Signals API — v1

Read-only, versioned, API-key-authenticated. Base path: `/api/v1`.

## Authentication
Send your key as `X-API-Key: omk_…` or `Authorization: Bearer omk_…`.
Keys are issued and revoked by the operator (see *Operator* below). Dashboard
logins and the dashboard token do **not** work here, and API keys do not work on
dashboard routes.

| Status | `error` | Meaning |
|---|---|---|
| 401 | `invalid_api_key` | Missing, malformed, unknown or revoked key |
| 429 | `rate_limited` | Over your per-key limit; honour `Retry-After` (seconds) |
| 503 | `key_store_unavailable` | We cannot verify keys right now. Retry; your key is not at fault |

Errors are `{"error", "message", "requestId"}`. Quote `requestId` in support requests.
Successful responses carry `X-RateLimit-Limit` / `X-RateLimit-Remaining`.

## Endpoints
### `GET /signals?symbol=&limit=50&since=`
Newest-first actionable signals (`limit` 1–200). Poll incrementally by passing the
largest `createdAt` you have seen as `since`.

Key fields: `side` (`LONG`/`SHORT`), `entry`, `stopLoss`, `targets[]`, `riskReward`,
`score` (0–100 engine score, **not a probability**), `confidence` (calibrated win
probability, or `null`), `confidenceBasis` (`calibrated`/`uncalibrated`),
`consensus`, `votes[]` (per-agent), `rationale[]`, `createdAt`, `ageMs`.

* `confidence: null` means there is not yet enough closed-trade history to claim a
  probability. Treat it as "unknown", never as 0 or 50 %.
* `dataQuality` lists problems found in a stored signal (`levels_missing`,
  `levels_incoherent`, `confidence_out_of_range`, `created_in_future`). Levels that
  fail the long/short sanity check are withheld (`null`), never corrected.
* `dataAvailable: false` means the signal store could not be reached: an empty
  `signals` list is then **not** evidence that no signals exist.

### `GET /market?symbols=EURUSD,XAUUSD`
One quote per requested symbol (default: all configured). `status` is `live`
(received within `maxAgeMs`), `stale` (a price exists but is older, or its arrival
time is unknown) or `no_data`. Use `ageMs` to apply your own tolerance.

Each quote also carries `marketOpen` (weekly calendar: crypto 24/7; FX, metals and crude
closed Friday 17:00 to Sunday 17:00 New York time, DST-aware; `null` for an unrecognised
instrument) and `closureExplainsAge`. The latter is `true` only for a non-live quote whose
market is closed *and* whose last tick arrived up to the closure, so a weekend gap is
distinguishable from a feed that died midweek. Not modelled: exchange holidays and the
daily 17:00-18:00 ET maintenance break (reported as open, so such gaps stay visible).
A symbol with no tick since a weekend restart is `no_data`, never excused: the integrity
guard refuses a closed market's old quote, and nothing is invented in its place.

### `GET /status`
`symbolsLive` / `symbolsTotal`, `symbolsStaleUnexplained` (non-live symbols *not* explained by
a closure: alert on this, since `symbolsLive` dips every weekend), `engineRunning`,
`signalStoreAvailable`. Check this
before trusting an empty or quiet feed.

## Compatibility
Additive changes only inside `v1` (new optional fields). Renaming, removing or
re-typing a field ships as `/api/v2`. Ignore fields you do not recognise.

## Operator
Owner-only (requires the owner `x-app-token`; a normal login is not enough):

    POST   /api/admin/api-keys        {"name": "Acme Bank"}  -> 201, key shown ONCE
    GET    /api/admin/api-keys                               -> list (never shows secrets)
    DELETE /api/admin/api-keys/{keyId}                       -> 204, revoked

Only a SHA-256 of the secret is stored. A key verified in the last 30 s is cached,
so revocation applies on this instance immediately; on a multi-instance deployment
allow up to 30 s. Default limit: `RATE_LIMIT_CLIENT_PER_MIN` (300) per key.


## `GET /api/v1/verdicts`

The engine's latest one-line answer for **every configured symbol**, so a quiet market is never
confused with a dead system. `status` is one of `SIGNAL` (just fired), `LIVE` (fired earlier, still
open), `WAIT` (no trade; `lean`, `leanStrength`, `scoreGap` and `missing` say how far away it is and
what is in the way), `NO_DATA` (no usable prices) or `ERROR` (the analysis failed: a fault, not a
WAIT). A lean is the agents' direction, not a prediction. Judge freshness by `ageMs`.
