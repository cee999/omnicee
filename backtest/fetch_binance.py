"""Download crypto candles from Binance's public API into the CSV the backtest reads.

    python -m backtest.fetch_binance --symbol BTCUSDT --interval 15m --days 365 --out BTCUSDT_M15.csv

Crypto only. For gold and forex, export bars from MT5 (File > Save as CSV on the chart, or the
history center) with columns time,open,high,low,close,volume. Binance blocks some regions; if
it does, run this on a machine where it works. NOTE: written without network access to Binance
in the build environment, so it has not been run against the real API.
"""

from __future__ import annotations

import argparse
import csv
import json
import time
import urllib.request

URL = "https://api.binance.com/api/v3/klines?symbol={s}&interval={i}&startTime={t}&limit=1000"
STEP_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000, "4h": 14_400_000}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--interval", default="15m", choices=sorted(STEP_MS))
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    start = int(time.time() * 1000) - a.days * 86_400_000
    rows: dict[int, list] = {}
    while start < time.time() * 1000:
        with urllib.request.urlopen(URL.format(s=a.symbol.upper(), i=a.interval, t=start), timeout=30) as r:
            batch = json.load(r)
        if not batch:
            break
        for k in batch:
            rows[int(k[0])] = [int(k[0]), k[1], k[2], k[3], k[4], k[5]]
        start = int(batch[-1][0]) + STEP_MS[a.interval]
        time.sleep(0.2)  # stay well inside the rate limit
    with open(a.out, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "open", "high", "low", "close", "volume"])
        w.writerows(rows[t] for t in sorted(rows))
    print(f"wrote {len(rows)} bars to {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
