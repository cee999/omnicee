"""Historical bars: loading a CSV and building higher timeframes without looking ahead."""

from __future__ import annotations

import csv
from bisect import bisect_right
from datetime import UTC, datetime
from pathlib import Path

from feeds.base import TF_MS

__all__ = ["HigherTimeframe", "load_csv", "resample"]

Bar = dict[str, float]


def _to_ms(raw: str) -> int:
    """Epoch seconds, epoch milliseconds or an ISO date-time, as UTC milliseconds."""
    text = raw.strip()
    try:
        n = float(text)
    except ValueError:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return int((dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp() * 1000)
    return int(n if n > 1e11 else n * 1000)


def load_csv(path: str | Path) -> tuple[list[Bar], int]:
    """Read ``time,open,high,low,close[,volume]``. Returns ``(bars, rejected)``.

    Bars come back oldest first and de-duplicated by time. A row that is not a coherent
    price bar is counted in ``rejected`` and dropped, never repaired.
    """
    bars: dict[int, Bar] = {}
    rejected = 0
    with open(path, newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise ValueError("empty file")
        cols = {c.strip().lower(): c for c in reader.fieldnames}
        missing = [c for c in ("time", "open", "high", "low", "close") if c not in cols]
        if missing:
            raise ValueError(f"missing columns: {', '.join(missing)} (found {list(cols)})")
        for row in reader:
            try:
                t = _to_ms(row[cols["time"]])
                o, h, lo, c = (float(row[cols[k]]) for k in ("open", "high", "low", "close"))
                v = float(row[cols["volume"]]) if "volume" in cols and row[cols["volume"]] else 0.0
            except (ValueError, TypeError):
                rejected += 1
                continue
            ok = min(o, h, lo, c) > 0 and h >= max(o, c, lo) and lo <= min(o, c, h) and v >= 0
            if not ok:
                rejected += 1
                continue
            bars[t] = {"time": t, "open": o, "high": h, "low": lo, "close": c, "volume": v}
    return [bars[t] for t in sorted(bars)], rejected


def resample(bars: list[Bar], tf_ms: int) -> list[Bar]:
    """Aggregate bars into ``tf_ms`` buckets (bucket open time = start of the bucket)."""
    out: dict[int, Bar] = {}
    for b in bars:
        key = b["time"] // tf_ms * tf_ms
        cur = out.get(key)
        if cur is None:
            out[key] = {**b, "time": key}
        else:
            cur["high"] = max(cur["high"], b["high"])
            cur["low"] = min(cur["low"], b["low"])
            cur["close"] = b["close"]
            cur["volume"] += b["volume"]
    return [out[k] for k in sorted(out)]


class HigherTimeframe:
    """A higher timeframe that only ever shows bars that had CLOSED by a given moment.

    The live system sees a still-forming higher-timeframe bar; here it is withheld, so a
    backtest can never use a high or close that had not happened yet. That is slightly
    more cautious than live, on purpose.
    """

    def __init__(self, base_bars: list[Bar], tf: str) -> None:
        self.tf = tf
        self.tf_ms = TF_MS[tf]
        self.bars = resample(base_bars, self.tf_ms)
        self._ends = [b["time"] + self.tf_ms for b in self.bars]

    def closed_by(self, moment_ms: int, limit: int = 300) -> list[Bar]:
        n = bisect_right(self._ends, moment_ms)
        return self.bars[max(0, n - limit):n]
