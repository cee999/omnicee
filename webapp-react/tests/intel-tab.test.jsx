import React from 'react';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, cleanup, within } from '@testing-library/react';
import IntelTab from '../src/components/IntelTab.jsx';

const NOW = Date.now();
afterEach(() => { cleanup(); localStorage.clear(); });
beforeEach(() => { window.matchMedia = (q) => ({ matches: false, media: q, addEventListener() {}, removeEventListener() {} }); });

const intel = {
  ok: true, enabled: true, asOf: NOW,
  sessions: { liquidity: 'peak', overlap: 'London / New York', fxWeekend: false, open: ['London', 'New York'], sessions: [
    { name: 'Sydney', open: false, minutes: 600, next: 'opens' }, { name: 'Tokyo', open: false, minutes: 700, next: 'opens' },
    { name: 'London', open: true, minutes: 180, next: 'closes' }, { name: 'New York', open: true, minutes: 480, next: 'closes' }] },
  risk: { score: 48, label: 'RISK-ON', coverage: 0.9, components: [
    { symbol: 'BTCUSDT', z: 2, weight: 1, why: 'risk asset', contribution: 2 }, { symbol: 'UUP', z: -1.5, weight: -0.8, why: 'dollar bid = risk-off', contribution: 1.2 }] },
  strength: { h24: { currencies: [{ ccy: 'EUR', strength: 0.4, rank: 1 }, { ccy: 'USD', strength: -0.3, rank: 2 }] }, d5: { currencies: [] } },
  movers: [{ symbol: 'BTCUSDT', price: 97000, chg24h: 3.2, chg5d: 8.1, z5d: 2.4 }, { symbol: 'EURUSD', price: 1.08, chg24h: -0.2, chg5d: 0.1, z5d: 0.3 }],
  volatility: { BTCUSDT: { percentile: 92, label: 'extreme', atrPct: 1.2, median: 0.5 }, EURUSD: { percentile: 30, label: 'normal', atrPct: 0.1, median: 0.1 } },
  correlation: { symbols: ['EURUSD', 'GBPUSD', 'BTCUSDT'], lookback: 120, matrix: [[1, 0.91, 0.1], [0.91, 1, null], [0.1, null, 1]],
    notable: [{ a: 'EURUSD', b: 'GBPUSD', r: 0.91, n: 118 }], clusters: [['EURUSD', 'GBPUSD']] },
};
const cell = (n, hit, verdict, edge = 0.2) => ({ n, hitRate: hit, ci95: [hit - 0.1, hit + 0.1], baselineHitRate: 0.42, expectancyR: edge, edgeR: edge, verdict });
const edge = { ok: true, timeframe: 'H1', timeframes: ['M15', 'H1', 'H4', 'D1'], symbols: ['EURUSD', 'XAUUSD'],
  setups: [{ key: 'range_breakout', label: 'Range breakout' }, { key: 'sr_rejection', label: 'Level rejection' }],
  cells: { EURUSD: { range_breakout: { L: cell(40, 0.6, 'supportive'), S: cell(5, 0.2, 'insufficient') }, sr_rejection: { L: cell(30, 0.3, 'unsupported', -0.2), S: cell(0, null, 'insufficient') } },
    XAUUSD: { range_breakout: { L: cell(22, 0.5, 'mixed', 0.05), S: cell(0, null, 'insufficient') }, sr_rejection: { L: cell(18, 0.45, 'mixed'), S: cell(0, null, 'insufficient') } } },
  pooled: { range_breakout: { L: cell(62, 0.56, 'supportive'), S: cell(5, 0.2, 'insufficient') }, sr_rejection: { L: cell(48, 0.36, 'unsupported', -0.1), S: cell(0, null, 'insufficient') } },
  tradeDefinition: 'entry at signal close, stop 1.5 ATR, target 1.5R' };
const fdr = { ok: true, family: { tested: 40, looksGood: 9, survivors: 1, tooFewTrades: 20 }, disclosure: 'Past results are not a forecast.',
  cells: [{ symbol: 'EURUSD', timeframe: 'H1', setup: 'range_breakout', direction: 'BUY', survivor: true, pValue: 0.0012, stable: true },
    { symbol: 'XAUUSD', timeframe: 'H1', setup: 'range_breakout', direction: 'BUY', survivor: false, pValue: 0.2, stable: true }], pooled: [] };
const opp = (id, symbol, direction, entry, stop) => ({ id, symbol, direction, entry, stop, target1: direction === 'BUY' ? entry + (entry - stop) * 1.5 : entry - (stop - entry) * 1.5,
  target2: entry, timeframe: 'H1', grade: 'A', confirmed: true, setupLabel: 'Range breakout', quality: 80 });
const scanner = { ok: true, enabled: true, updatedAt: NOW, seriesScanned: 8, opportunities: [opp('a', 'EURUSD', 'BUY', 1.085, 1.08), opp('b', 'GBPUSD', 'BUY', 1.27, 1.265)], reads: {}, confluence: {}, record: null };

const fetcher = vi.fn(async (path) => {
  if (path.startsWith('/api/intel')) return intel;
  if (path.startsWith('/api/edge-matrix')) return edge;
  if (path.startsWith('/api/edge')) return fdr;
  if (path.startsWith('/api/scanner')) return scanner;
  throw new Error(`unexpected ${path}`);
});
const mount = () => render(<IntelTab fetcher={fetcher} symbols={['EURUSD', 'GBPUSD', 'BTCUSDT']} now={NOW} />);

describe('IntelTab', () => {
  it('overview shows sessions with countdowns, risk regime, strength, movers and volatility', async () => {
    mount();
    await waitFor(() => screen.getByText('RISK-ON +48'));
    const sess = screen.getByRole('region', { name: 'Trading sessions' });
    expect(within(sess).getByText('closes in 3h 0m')).toBeTruthy();
    expect(within(sess).getByText('opens in 10h 0m')).toBeTruthy();
    expect(within(sess).getByText(/London \/ New York overlap/)).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Currency strength' }).textContent).toMatch(/EUR/);
    expect(within(screen.getByRole('region', { name: 'Market movers' })).getByText('+2.4σ')).toBeTruthy();   // unusual move flagged
    expect(within(screen.getByRole('region', { name: 'Volatility' })).getByText('extreme')).toBeTruthy();
  });

  it('correlation view warns when assets are effectively the same bet', async () => {
    mount();
    fireEvent.click(await screen.findByRole('tab', { name: 'Correlation' }));
    await waitFor(() => screen.getByRole('region', { name: 'Correlation matrix' }));
    expect(screen.getByText(/effectively the same bet/)).toBeTruthy();
    expect(screen.getAllByText('0.91').length).toBeGreaterThan(0);
  });

  it('Edge Lab shows evidence per cell, flags no-edge and explains it plainly', async () => {
    mount();
    fireEvent.click(await screen.findByRole('tab', { name: 'Edge Lab' }));
    await waitFor(() => screen.getByRole('region', { name: 'Edge matrix' }));
    expect(screen.getByText(/survive a false-discovery correction/).textContent).toMatch(/Only 1 survive/);
    fireEvent.click(screen.getByRole('button', { name: /Range breakout EURUSD: 40 cases, Edge, passes the false-discovery test/ }));
    expect(await screen.findByText(/Passes the false-discovery test and is positive in both halves/)).toBeTruthy();
    const detail = await screen.findByText(/Range breakout · Buy · EURUSD H1/);
    expect(detail).toBeTruthy();
    const panel = within(detail.closest('section'));
    expect(panel.getByText('60%')).toBeTruthy();                                       // hit rate
    expect(panel.getByText('42%')).toBeTruthy();                                       // random baseline
    fireEvent.click(screen.getByRole('button', { name: /Level rejection EURUSD: 30 cases, No edge/ }));
    expect(await screen.findByText(/History does not back this setup here/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Sell setups' }));
    expect(screen.getByRole('button', { name: /Range breakout EURUSD: 5 cases, Too few/ })).toBeTruthy();
  });

  it('Risk desk sizes live setups exactly and reports correlated concentration', async () => {
    mount();
    fireEvent.click(await screen.findByRole('tab', { name: 'Risk desk' }));
    const sized = await screen.findByRole('region', { name: 'Sized setups' });
    await waitFor(() => expect(within(sized).getAllByText(/20,000 EUR/).length).toBe(1));        // 1% of 10k over 50 pips
    expect(within(sized).getAllByText('0.20')).toHaveLength(2);                                  // lots: EURUSD and GBPUSD both 20k units
    const heat = screen.getByRole('region', { name: 'Portfolio heat' });
    expect(within(heat).getByText('98%')).toBeTruthy();                                          // sqrt(2+2*0.91)/2 = 97.7%: two correlated longs are ~one bet
    expect(within(heat).getByText(/would be the same bet/)).toBeTruthy();
    // changing risk re-sizes and is remembered
    const risk = screen.getByLabelText('Risk per trade (%)');
    fireEvent.change(risk, { target: { value: '0.5' } });
    await waitFor(() => expect(within(sized).getByText(/10,000 EUR/)).toBeTruthy());
    expect(JSON.parse(localStorage.getItem('omnicee.riskdesk.v1')).riskPct).toBe('0.5');
  });

  it('manual calculator refuses an invalid stop instead of inventing a size', async () => {
    mount();
    fireEvent.click(await screen.findByRole('tab', { name: 'Risk desk' }));
    const calc = await screen.findByRole('region', { name: 'Manual calculator' });
    fireEvent.change(within(calc).getByLabelText('Entry price'), { target: { value: '1.08' } });
    fireEvent.change(within(calc).getByLabelText('Stop price'), { target: { value: '1.08' } });
    expect(within(calc).getByText(/Stop must differ from entry/)).toBeTruthy();
    fireEvent.change(within(calc).getByLabelText('Stop price'), { target: { value: '1.075' } });
    await waitFor(() => expect(within(calc).getByText(/20,000/)).toBeTruthy());
  });

  it('shows an error instead of a blank screen when the server is unreachable', async () => {
    render(<IntelTab fetcher={vi.fn(async () => { throw new Error('boom'); })} symbols={['EURUSD']} now={NOW} />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/boom/));
  });
});
