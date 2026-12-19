# Backtest

Answers one question honestly: *would this signal logic have made money on past data, after costs?*

```bash
# crypto: download, then run
python -m backtest.fetch_binance --symbol BTCUSDT --interval 15m --days 365 --out BTCUSDT_M15.csv
python -m backtest.run --csv BTCUSDT_M15.csv --symbol BTCUSDT --timeframe M15 --cost-bps 6 --step 2 --out report.json

# gold / forex: export M15 bars from MT5 as time,open,high,low,close,volume, then
python -m backtest.run --csv XAUUSD_M15.csv --symbol XAUUSD --timeframe M15 --cost-bps 3 --pip-size 0.01
```

Speed is about 15 ms per analysis, so a year of M15 bars with `--step 2` takes roughly 10 minutes.

## What makes it hard to fool
- A trade fills at the **next** bar's open, never at the price that produced the signal.
- Spread and slippage are paid on the way in and out (`--cost-bps`, round trip).
- If one bar touches both stop and target, the **stop** is scored.
- Higher timeframes show only bars that had **closed**; nothing from the future leaks in.
- Results are in **R** (multiples of the risk taken), net of costs, split into a first part and an unseen part.
- The verdict is "NOT PROVEN" under 30 trades or when the 95% range for the average R includes zero.

## What it does not cover
It replays the pipeline (regime, agents, consensus, risk gates, levels) plus the score threshold. It does
**not** replay Monte Carlo, Bayesian, ensemble veto, gold desk, session filter, news or COT, nor real
fills. Live results will differ, usually for the worse. There is no tuning loop here: if you adjust
thresholds after seeing a result, judge the change only on data you had not looked at.
