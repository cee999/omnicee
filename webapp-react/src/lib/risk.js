// Position sizing and portfolio heat. Pure functions, no I/O, every assumption written down.
//
// Sizing rule (the standard fixed-fractional one):
//     units = (balance * risk%) / (|entry - stop| * quote->USD)
// so that being stopped out loses exactly risk% of the account, before slippage and fees.
//
// Contract assumptions (spot / CFD style, the way these markets are normally quoted):
//   EURUSD, GBPUSD   units of base currency; 1 lot = 100,000; quote currency is USD   (P&L per unit = price move)
//   USDJPY           units of USD; quote currency is JPY, so P&L per unit = price move / price  (JPY -> USD)
//   XAUUSD           troy ounces; 1 lot = 100 oz
//   USOIL            barrels;     1 lot = 1,000 bbl
//   UUP              ETF shares;  1 lot = 1 share
//   BTCUSDT, ETHUSDT coins;       1 lot = 1 coin
// Brokers differ (lot sizes, contract multipliers, margin): treat the output as a planning figure and confirm
// the contract specification with your venue before trading.

export const SPECS = {
  EURUSD: { label: 'EUR/USD', unit: 'EUR', lot: 100000, toUsd: () => 1, baseIsUsd: false },
  GBPUSD: { label: 'GBP/USD', unit: 'GBP', lot: 100000, toUsd: () => 1, baseIsUsd: false },
  USDJPY: { label: 'USD/JPY', unit: 'USD', lot: 100000, toUsd: (px) => 1 / px, baseIsUsd: true },
  XAUUSD: { label: 'Gold', unit: 'oz', lot: 100, toUsd: () => 1, baseIsUsd: false },
  USOIL: { label: 'WTI Oil', unit: 'bbl', lot: 1000, toUsd: () => 1, baseIsUsd: false },
  UUP: { label: 'Dollar ETF', unit: 'sh', lot: 1, toUsd: () => 1, baseIsUsd: false },
  BTCUSDT: { label: 'Bitcoin', unit: 'BTC', lot: 1, toUsd: () => 1, baseIsUsd: false },
  ETHUSDT: { label: 'Ethereum', unit: 'ETH', lot: 1, toUsd: () => 1, baseIsUsd: false },
};

const finite = (x) => typeof x === 'number' && Number.isFinite(x);

/** Size one trade. Returns {ok:false,error} for anything that cannot be sized safely. */
export function positionSize({ symbol, balance, riskPct, entry, stop, target1, target2 }) {
  const spec = SPECS[symbol];
  if (!spec) return { ok: false, error: `No contract specification for ${symbol}` };
  if (!finite(balance) || balance <= 0) return { ok: false, error: 'Enter your account balance' };
  if (!finite(riskPct) || riskPct <= 0 || riskPct > 100) return { ok: false, error: 'Risk per trade must be between 0 and 100%' };
  if (![entry, stop].every(finite) || entry <= 0 || stop <= 0) return { ok: false, error: 'Entry and stop must be positive prices' };
  const dist = Math.abs(entry - stop);
  if (dist === 0) return { ok: false, error: 'Stop must differ from entry' };
  const riskUsd = (balance * riskPct) / 100;
  const perUnitUsd = dist * spec.toUsd(entry);
  const units = riskUsd / perUnitUsd;
  const notionalUsd = spec.baseIsUsd ? units : units * entry;
  const reward = (t) => (finite(t) ? Math.abs(t - entry) * spec.toUsd(entry) * units : null);
  return {
    ok: true, symbol, unit: spec.unit, riskUsd, units, lots: units / spec.lot, notionalUsd,
    leverage: notionalUsd / balance, stopPct: (dist / entry) * 100,
    reward1Usd: reward(target1), reward2Usd: reward(target2),
  };
}

/**
 * Portfolio heat for a set of simultaneous trades, each risking the same amount.
 * Loss of trade i is proportional to its direction s_i (+1 buy, -1 sell); with return correlations r_ij the
 * combined 1-sigma risk is  sqrt( sum_i sum_j s_i s_j r_ij ) * riskPerTrade.
 *   concentration = effective / nominal:  1.0 = all the same bet, 1/sqrt(n) = fully independent,
 *   lower still = hedged. Unknown correlations are treated as 0 (independent), which is optimistic, so
 *   pairs we have no data for are reported in `unknownPairs`.
 */
export function portfolioHeat(trades, corr, riskUsd) {
  const n = trades.length;
  if (!n) return { n: 0, nominalUsd: 0, effectiveUsd: 0, concentration: null, sameBet: [], hedges: [], unknownPairs: 0 };
  const idx = Object.fromEntries((corr?.symbols || []).map((s, i) => [s, i]));
  const r = (a, b) => {
    if (a === b) return 1;
    const v = corr?.matrix?.[idx[a]]?.[idx[b]];
    return finite(v) ? v : null;
  };
  let sum = 0;
  let unknown = 0;
  const sameBet = [];
  const hedges = [];
  for (let i = 0; i < n; i += 1) {
    for (let j = 0; j < n; j += 1) {
      const si = trades[i].direction === 'BUY' ? 1 : -1;
      const sj = trades[j].direction === 'BUY' ? 1 : -1;
      const rij = r(trades[i].symbol, trades[j].symbol);
      if (rij === null && i < j) unknown += 1;
      sum += si * sj * (rij ?? 0);
      if (i < j && rij !== null) {
        const eff = si * sj * rij;
        const pair = { a: trades[i].symbol, b: trades[j].symbol, effective: Math.round(eff * 100) / 100 };
        if (eff >= 0.7) sameBet.push(pair);
        else if (eff <= -0.7) hedges.push(pair);
      }
    }
  }
  const effective = Math.sqrt(Math.max(0, sum)) * riskUsd;
  const nominal = n * riskUsd;
  return { n, nominalUsd: nominal, effectiveUsd: effective, concentration: effective / nominal, sameBet, hedges, unknownPairs: unknown };
}
