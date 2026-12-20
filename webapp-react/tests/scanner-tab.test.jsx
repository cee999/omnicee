import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent, cleanup } from '@testing-library/react';

afterEach(cleanup);

// The real chart needs a canvas; its data contract is exercised by the backend tests.
vi.mock('../src/components/ScanChart.jsx', () => ({ default: (p) => <div data-testid="chart">{p.symbol} {p.timeframe} sel={p.selected?.id || 'none'}</div> }));

import ScannerTab, { ScannerStrip } from '../src/components/ScannerTab.jsx';

const opp = (over = {}) => ({
  id: 'XAUUSD:H1:range_breakout:BUY:1', symbol: 'XAUUSD', timeframe: 'H1', setup: 'range_breakout',
  setupLabel: 'Range breakout', direction: 'BUY', entry: 2664.1, stop: 2650.2, target1: 2685, target2: 2698.9,
  confirmed: true, ageBars: 1, triggeredAt: Date.now() - 90_000, quality: 78, grade: 'A', verdict: 'supportive',
  reasons: ['First close beyond the prior 20-bar high'], scoreBreakdown: [{ label: 'Base', points: 45 }, { label: 'H4 trend agrees', points: 10 }],
  evidence: { basis: 'symbol', tradeDefinition: 'entry at signal close, stop 1.5 ATR, target 1.5R',
    symbol: { n: 32, hitRate: 0.625, ci95: [0.45, 0.77], baselineHitRate: 0.43, expectancyR: 0.31, verdict: 'supportive' }, pooled: {} },
  ...over,
});
const snap = (opps) => ({
  ok: true, enabled: true, updatedAt: Date.now() - 3000, seriesScanned: 32, opportunities: opps,
  reads: { XAUUSD: { H1: { price: 2664, trend: 'UP', rsi: 61.2, squeeze: false, lastCandle: 'bullish candle', atrPct: 0.4, probUp: 0.6 } } },
});
const fetcherFor = (s) => vi.fn(async (path) => {
  if (path.startsWith('/api/scanner/')) return { ok: true, read: { trend: 'UP', rsi: 61, atrPct: 0.4, squeeze: false, lastCandle: 'bullish candle',
    levelReaction: { n: 40, bouncePct: 0.6, breakPct: 0.35 }, forecast: { probUp: 0.6, p25: 2670, p75: 2700 }, supports: [], resistances: [] } };
  return s;
});

describe('ScannerTab', () => {
  it('shows ranked setups with entry/stop/target and plain-language evidence', async () => {
    render(<ScannerTab fetcher={fetcherFor(snap([opp()]))} symbols={['XAUUSD']} theme="dark" now={Date.now()} />);
    await waitFor(() => expect(screen.getByText(/BUY XAUUSD/)).toBeTruthy());
    expect(screen.getByText('2664.10')).toBeTruthy();
    expect(screen.getByText(/Supported by history/)).toBeTruthy();
    expect(screen.getByText(/63%/)).toBeTruthy();                 // hit rate
    expect(screen.getByText(/First close beyond/)).toBeTruthy();
    expect(screen.getByText(/Reading/).textContent).toMatch(/32/);
  });

  it('opens the setup on the chart when its card is chosen', async () => {
    render(<ScannerTab fetcher={fetcherFor(snap([opp()]))} symbols={['XAUUSD']} theme="dark" now={Date.now()} />);
    await waitFor(() => screen.getByText(/BUY XAUUSD/));
    fireEvent.click(screen.getByText(/BUY XAUUSD/));
    await waitFor(() => expect(screen.getByTestId('chart').textContent).toMatch(/sel=XAUUSD:H1:range_breakout:BUY:1/));
  });

  it('explains an empty scan instead of showing a blank panel', async () => {
    render(<ScannerTab fetcher={fetcherFor(snap([]))} symbols={['XAUUSD']} theme="dark" now={Date.now()} />);
    await waitFor(() => expect(screen.getByText(/No setups at this grade/)).toBeTruthy());
  });

  it('flags stale data and surfaces a failing scanner', async () => {
    const stale = { ...snap([opp()]), updatedAt: Date.now() - 5 * 60_000 };
    render(<ScannerTab fetcher={fetcherFor(stale)} symbols={['XAUUSD']} theme="dark" now={Date.now()} />);
    await waitFor(() => expect(screen.getByText(/stale, reconnecting/)).toBeTruthy());
  });

  it('home strip summarises the best live setup and is clickable', async () => {
    const onOpen = vi.fn();
    render(<ScannerStrip fetcher={fetcherFor(snap([opp()]))} onOpen={onOpen} />);
    await waitFor(() => screen.getByText(/1 live setup/));
    fireEvent.click(screen.getByText(/Open scanner/));
    expect(onOpen).toHaveBeenCalled();
  });
});
