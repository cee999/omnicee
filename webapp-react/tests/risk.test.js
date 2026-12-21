import { describe, it, expect } from 'vitest';
import { positionSize, portfolioHeat, SPECS } from '../src/lib/risk.js';

const base = { balance: 10000, riskPct: 1 };

describe('positionSize', () => {
  it('EURUSD: 1% of 10k over a 50-pip stop is 20,000 units = 0.2 lots', () => {
    const s = positionSize({ ...base, symbol: 'EURUSD', entry: 1.085, stop: 1.08, target1: 1.0925 });
    expect(s.ok).toBe(true);
    expect(s.riskUsd).toBeCloseTo(100, 9);
    expect(s.units).toBeCloseTo(20000, 6);
    expect(s.lots).toBeCloseTo(0.2, 9);
    expect(s.notionalUsd).toBeCloseTo(21700, 4);
    expect(s.reward1Usd).toBeCloseTo(150, 6);                       // target is 1.5x the stop distance
  });

  it('USDJPY converts the JPY loss back to USD (a naive formula is ~150x off)', () => {
    const s = positionSize({ ...base, symbol: 'USDJPY', entry: 150, stop: 149.5 });
    expect(s.units).toBeCloseTo(30000, 4);                          // 100 / (0.5/150)
    expect(s.notionalUsd).toBeCloseTo(30000, 4);                    // base currency IS dollars
    // verify by simulating the stop-out: 30000 USD * (149.5-150) JPY / 149.5 ... loss in USD at the stop price
    const lossJpy = s.units * 0.5;
    expect(lossJpy / 150).toBeCloseTo(100, 6);
  });

  it('gold and crypto size in their own units', () => {
    const g = positionSize({ ...base, symbol: 'XAUUSD', entry: 2650, stop: 2635 });
    expect(g.units).toBeCloseTo(100 / 15, 9);
    expect(g.lots).toBeCloseTo(100 / 15 / 100, 9);
    const b = positionSize({ balance: 50000, riskPct: 0.5, symbol: 'BTCUSDT', entry: 97000, stop: 95000 });
    expect(b.units).toBeCloseTo(250 / 2000, 9);
    expect(b.leverage).toBeCloseTo((0.125 * 97000) / 50000, 9);
  });

  it('works for a SELL (stop above entry) exactly like a BUY', () => {
    const buy = positionSize({ ...base, symbol: 'GBPUSD', entry: 1.27, stop: 1.265 });
    const sell = positionSize({ ...base, symbol: 'GBPUSD', entry: 1.27, stop: 1.275 });
    expect(sell.units).toBeCloseTo(buy.units, 6);          // equal to ~1e-6 of a unit; float noise only
  });

  it('refuses anything that cannot be sized safely instead of guessing', () => {
    expect(positionSize({ ...base, symbol: 'DOGE', entry: 1, stop: 0.9 }).ok).toBe(false);
    expect(positionSize({ balance: 0, riskPct: 1, symbol: 'EURUSD', entry: 1.08, stop: 1.07 }).error).toMatch(/balance/);
    expect(positionSize({ balance: 1000, riskPct: 0, symbol: 'EURUSD', entry: 1.08, stop: 1.07 }).ok).toBe(false);
    expect(positionSize({ balance: 1000, riskPct: 101, symbol: 'EURUSD', entry: 1.08, stop: 1.07 }).ok).toBe(false);
    expect(positionSize({ ...base, symbol: 'EURUSD', entry: 1.08, stop: 1.08 }).error).toMatch(/differ/);
    expect(positionSize({ ...base, symbol: 'EURUSD', entry: NaN, stop: 1.08 }).ok).toBe(false);
    expect(Object.keys(SPECS)).toHaveLength(8);
  });
});

describe('portfolioHeat', () => {
  const corr = { symbols: ['EURUSD', 'GBPUSD', 'BTCUSDT'], matrix: [[1, 0.9, 0.1], [0.9, 1, null], [0.1, null, 1]] };
  const buy = (symbol) => ({ symbol, direction: 'BUY' });
  const sell = (symbol) => ({ symbol, direction: 'SELL' });

  it('two highly correlated longs are almost one trade', () => {
    const h = portfolioHeat([buy('EURUSD'), buy('GBPUSD')], corr, 100);
    expect(h.nominalUsd).toBe(200);
    expect(h.effectiveUsd).toBeCloseTo(Math.sqrt(2 + 2 * 0.9) * 100, 9);     // 194.9
    expect(h.concentration).toBeCloseTo(0.9747, 3);
    expect(h.sameBet).toEqual([{ a: 'EURUSD', b: 'GBPUSD', effective: 0.9 }]);
  });

  it('long one, short the other correlated asset is a hedge and shrinks risk', () => {
    const h = portfolioHeat([buy('EURUSD'), sell('GBPUSD')], corr, 100);
    expect(h.effectiveUsd).toBeCloseTo(Math.sqrt(2 - 1.8) * 100, 9);
    expect(h.hedges).toHaveLength(1);
    expect(h.concentration).toBeLessThan(0.25);
  });

  it('uncorrelated trades diversify to 1/sqrt(n); same symbol twice is fully concentrated', () => {
    const ind = { symbols: ['A', 'B', 'C', 'D'], matrix: [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]] };
    const h = portfolioHeat(['A', 'B', 'C', 'D'].map(buy), ind, 50);
    expect(h.concentration).toBeCloseTo(0.5, 9);
    expect(portfolioHeat([buy('EURUSD'), buy('EURUSD')], corr, 100).concentration).toBeCloseTo(1, 9);
  });

  it('counts pairs it has no correlation for instead of silently assuming independence', () => {
    const h = portfolioHeat([buy('GBPUSD'), buy('BTCUSDT')], corr, 100);
    expect(h.unknownPairs).toBe(1);
    expect(portfolioHeat([], corr, 100).n).toBe(0);
  });
});
