import React from 'react';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, cleanup, act, within } from '@testing-library/react';

// The real charts need a canvas / third-party scripts; their data contract is covered by the backend tests.
vi.mock('../src/components/ScanChart.jsx', () => ({
  default: (p) => <div data-testid="chart">{p.symbol} {p.timeframe} sel={p.selected?.id || 'none'} compact={String(p.compact)}</div>,
}));
vi.mock('../src/components/terminal/TradingViewFrame.jsx', () => ({ default: (p) => <div data-testid="tv">TV {p.symbol}</div> }));

import ScannerTab, { ScannerStrip } from '../src/components/ScannerTab.jsx';

const setWide = (wide) => {
  window.matchMedia = (q) => ({ matches: wide && q.includes('1100'), media: q, addEventListener() {}, removeEventListener() {} });
};
beforeEach(() => setWide(false));
afterEach(() => { cleanup(); vi.useRealTimers(); });

const opp = (over = {}) => ({
  id: 'XAUUSD:H1:range_breakout:BUY:1', symbol: 'XAUUSD', timeframe: 'H1', setup: 'range_breakout',
  setupLabel: 'Range breakout', direction: 'BUY', entry: 2664.1, stop: 2650.2, target1: 2685, target2: 2698.9,
  confirmed: true, ageBars: 1, triggeredAt: Date.now() - 90_000, quality: 78, grade: 'A', verdict: 'supportive',
  reasons: ['First close beyond the prior 20-bar high'], scoreBreakdown: [{ label: 'Base', points: 45 }, { label: 'H4 trend agrees', points: 10 }],
  evidence: { basis: 'symbol', tradeDefinition: 'entry at signal close, stop 1.5 ATR, target 1.5R',
    symbol: { n: 32, hitRate: 0.625, ci95: [0.45, 0.77], baselineHitRate: 0.43, expectancyR: 0.31, verdict: 'supportive' }, pooled: {} },
  ...over,
});
const conf = (symbol, score, label) => ({ symbol, score, label, agreement: '3 of 4 timeframes trending up',
  components: [{ label: 'Trend across timeframes', weightPct: 50, value: 70 }, { label: '12-bar statistical forecast', weightPct: 20, value: 20 }, { label: 'Live setups (quality-weighted)', weightPct: 30, value: 40 }] });
const record = (over = {}) => ({ n: 0, open: 3, wins: 0, losses: 0, timeouts: 0, hitRate: null, ci95: [0, 1], expectancyR: null,
  byGrade: { A: { n: 0 }, B: { n: 0 }, C: { n: 0 }, D: { n: 0 } }, recent: [], ...over });
const snap = (opps, extra = {}) => ({
  ok: true, enabled: true, updatedAt: Date.now() - 3000, seriesScanned: 32, opportunities: opps,
  confluence: { XAUUSD: conf('XAUUSD', 62, 'STRONG BUY'), EURUSD: conf('EURUSD', -30, 'SELL') },
  record: record(),
  reads: {
    XAUUSD: { H1: { price: 2664, trend: 'UP', rsi: 61.2, squeeze: false, lastCandle: 'bullish candle', atrPct: 0.4, probUp: 0.6 }, H4: { trend: 'UP' }, D1: { trend: 'DOWN' } },
    EURUSD: { H1: { price: 1.08, trend: 'DOWN', rsi: 40, squeeze: true, lastCandle: 'doji (indecision)', atrPct: 0.1, probUp: 0.4 } },
  },
  ...extra,
});
const detailBody = { ok: true, read: { trend: 'UP', rsi: 61, atrPct: 0.4, squeeze: false, lastCandle: 'bullish candle',
  levelReaction: { n: 40, bouncePct: 0.6, breakPct: 0.35 }, forecast: { probUp: 0.6, p25: 2670, p75: 2700 }, supports: [], resistances: [] } };
const fetcherFor = (s) => vi.fn(async (path) => (path.startsWith('/api/scanner/') ? detailBody : s));
const mount = (s, props = {}) => render(<ScannerTab fetcher={fetcherFor(s)} symbols={['XAUUSD', 'EURUSD']} theme="dark" now={Date.now()} {...props} />);

describe('ScannerTab on a phone', () => {
  it('opens on the setups view with ranked cards and plain-language evidence', async () => {
    mount(snap([opp()]));
    await waitFor(() => expect(screen.getByText(/BUY XAUUSD/)).toBeTruthy());
    expect(screen.getByText('2664.10')).toBeTruthy();
    expect(screen.getByText(/Backed by history/)).toBeTruthy();
    expect(screen.getByText(/63%/)).toBeTruthy();
    expect(screen.queryByTestId('chart')).toBeNull();                      // chart lives on its own view
    expect(screen.getByRole('tab', { name: /Setups \(1\)/ })).toBeTruthy();
  });

  it('tapping a setup jumps to the chart with that setup drawn', async () => {
    mount(snap([opp()]));
    await waitFor(() => screen.getByText(/BUY XAUUSD/));
    fireEvent.click(screen.getByText(/BUY XAUUSD/));
    await waitFor(() => expect(screen.getByTestId('chart').textContent).toMatch(/sel=XAUUSD:H1:range_breakout:BUY:1 compact=true/));
    expect(screen.getByText(/← Setups/)).toBeTruthy();
    fireEvent.click(screen.getByText(/← Setups/));
    await waitFor(() => expect(screen.queryByTestId('chart')).toBeNull());
  });

  it('shows market bias strongest-first and opens a market from the Markets view', async () => {
    mount(snap([opp()]));
    await waitFor(() => screen.getByRole('list', { name: /Market bias/ }));
    const chips = within(screen.getByRole('list', { name: /Market bias/ })).getAllByRole('listitem');
    expect(chips[0].textContent).toMatch(/XAUUSD.*STRONG BUY/);
    expect(chips[1].textContent).toMatch(/EURUSD.*SELL/);
    fireEvent.click(screen.getByRole('tab', { name: 'Markets' }));
    await waitFor(() => expect(screen.getAllByText(/▲|▼/).length).toBeGreaterThan(0));
    fireEvent.click(screen.getByText('EURUSD'));
    await waitFor(() => expect(screen.getByTestId('chart').textContent).toMatch(/EURUSD/));
  });

  it('chart view explains the bias, the levels behaviour and the forecast', async () => {
    mount(snap([opp()]));
    await waitFor(() => screen.getByText(/BUY XAUUSD/));
    fireEvent.click(screen.getByRole('tab', { name: 'Chart' }));
    await waitFor(() => expect(screen.getByText(/bounced 60% · broken 35%/)).toBeTruthy());
    expect(screen.getByText(/3 of 4 timeframes trending up/)).toBeTruthy();
    expect(screen.getByText(/60% chance higher/)).toBeTruthy();
  });

  it('can switch the chart to TradingView and back, and says overlays are unavailable there', async () => {
    mount(snap([opp()]));
    fireEvent.click(await screen.findByRole('tab', { name: 'Chart' }));
    fireEvent.click(await screen.findByRole('button', { name: 'TradingView' }));
    expect(screen.getByTestId('tv')).toBeTruthy();
    expect(screen.queryByTestId('chart')).toBeNull();
    expect(screen.getByText(/can't appear on it/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Scanner' }));
    expect(screen.getByTestId('chart')).toBeTruthy();
  });

  it('track record starts honest (nothing resolved) and shows real numbers once calls resolve', async () => {
    const { unmount } = mount(snap([opp()]));
    fireEvent.click(await screen.findByRole('button', { name: /Live track record/ }));
    expect(screen.getByText(/Every confirmed call is tracked/)).toBeTruthy();
    unmount();
    mount(snap([opp()], { record: record({ n: 10, wins: 6, losses: 3, timeouts: 1, hitRate: 0.6, ci95: [0.31, 0.83], expectancyR: 0.42,
      byGrade: { A: { n: 6, hitRate: 0.67 }, B: { n: 4, hitRate: 0.5 }, C: { n: 0 }, D: { n: 0 } },
      recent: [{ id: 'r1', outcome: 'win', r: 1.5, symbol: 'XAUUSD', timeframe: 'H1', direction: 'BUY', setupLabel: 'Range breakout' }] }) }));
    fireEvent.click(await screen.findByRole('button', { name: /Live track record/ }));
    expect(screen.getByText(/likely range of 31%–83%/)).toBeTruthy();
    expect(screen.getByText('+0.42R')).toBeTruthy();
    expect(screen.getByText('Target')).toBeTruthy();
  });

  it('filters by direction', async () => {
    mount(snap([opp(), opp({ id: 's1', symbol: 'EURUSD', direction: 'SELL', grade: 'B', quality: 66 })]));
    await waitFor(() => screen.getByText(/SELL EURUSD/));
    fireEvent.click(screen.getByRole('button', { name: 'Buy' }));
    await waitFor(() => expect(screen.queryByText(/SELL EURUSD/)).toBeNull());
    expect(screen.getByText(/BUY XAUUSD/)).toBeTruthy();
  });

  it('explains an empty scan, flags stale data and surfaces the error', async () => {
    mount(snap([]));
    await waitFor(() => expect(screen.getByText(/No setups match this filter/)).toBeTruthy());
    cleanup();
    mount({ ...snap([opp()]), updatedAt: Date.now() - 5 * 60_000 });
    await waitFor(() => expect(screen.getByText(/stale, reconnecting/)).toBeTruthy());
    cleanup();
    render(<ScannerTab fetcher={vi.fn(async () => { throw new Error('boom'); })} symbols={['XAUUSD']} theme="dark" now={Date.now()} />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/boom/));
  });

  it('alerts when a NEW confirmed A/B setup appears, but not for the first snapshot', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const first = snap([opp()]);
    const second = snap([opp(), opp({ id: 'new1', symbol: 'EURUSD', direction: 'SELL', grade: 'A', quality: 81 })]);
    let calls = 0;
    const fetcher = vi.fn(async (path) => {
      if (path.startsWith('/api/scanner/')) return detailBody;
      calls += 1;
      return calls === 1 ? first : second;
    });
    render(<ScannerTab fetcher={fetcher} symbols={['XAUUSD', 'EURUSD']} theme="dark" now={Date.now()} />);
    await waitFor(() => screen.getByText(/BUY XAUUSD/));
    expect(screen.queryByRole('status')).toBeNull();
    await act(async () => { vi.advanceTimersByTime(6500); });
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/New A-grade sell: EURUSD/));
  });
});

describe('ScannerTab on desktop', () => {
  it('shows chart and setups side by side with no view switch', async () => {
    setWide(true);
    mount(snap([opp()]));
    await waitFor(() => expect(screen.getByText(/BUY XAUUSD/)).toBeTruthy());
    expect(screen.getByTestId('chart').textContent).toMatch(/compact=false/);
    expect(screen.queryByRole('tab', { name: 'Markets' })).toBeNull();
    expect(screen.getByRole('region', { name: 'Markets' })).toBeTruthy();       // markets panel is on the page too
    expect(screen.getByRole('region', { name: 'Live setups' })).toBeTruthy();
  });
});

describe('ScannerStrip', () => {
  it('summarises the best live setup and is clickable', async () => {
    const onOpen = vi.fn();
    render(<ScannerStrip fetcher={fetcherFor(snap([opp()]))} onOpen={onOpen} />);
    await waitFor(() => screen.getByText(/1 live setup/));
    fireEvent.click(screen.getByText(/Open scanner/));
    expect(onOpen).toHaveBeenCalled();
  });
});
