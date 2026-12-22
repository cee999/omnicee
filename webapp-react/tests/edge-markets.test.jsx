import React from 'react';
import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import EdgeTab, { explainCell, verdictLine } from '../src/components/EdgeTab.jsx';
import MarketsTab, { describePair } from '../src/components/MarketsTab.jsx';

afterEach(cleanup);

const cell = (o = {}) => ({
  symbol: 'XAUUSD', timeframe: 'H1', setup: 'range_breakout', label: 'Range breakout', direction: 'BUY',
  n: 60, wins: 30, hitRate: 0.5, ci95: [0.37, 0.63], baselineHitRate: 0.3, expectancyR: 0.4, edgeR: 0.3,
  pValue: 0.0004, stable: true, survivor: true, verdict: 'supportive', ...o,
});
const edge = (cells, fam) => ({ ok: true, enabled: true, cells, pooled: [], family: fam, pooledFamily: fam, disclosure: 'Past results are not a forecast.' });
const fetcherOf = (body) => vi.fn(async () => body);

describe('Edge Lab wording', () => {
  it('says plainly when nothing survives', () => {
    expect(verdictLine({ tested: 100, looksGood: 9, survivors: 0 }).text).toMatch(/None of the 100/);
    expect(verdictLine({ tested: 100, looksGood: 9, survivors: 0 }).tone).toBe('warn');
  });
  it('says how many survivors there are and how many were probably luck', () => {
    expect(verdictLine({ tested: 100, looksGood: 9, survivors: 2 }).text).toMatch(/2 of 100.*7 were probably chance/);
  });
  it('explains a row in plain English with the luck figure', () => {
    const t = explainCell(cell(), (s) => s);
    expect(t).toMatch(/60 past buy setups on XAUUSD/);
    expect(t).toMatch(/50% of the time/);
    expect(t).toMatch(/under 0.1%/);
    expect(t).toMatch(/passes the multiple-testing check/);
  });
  it('does not trust a row that failed the stability check', () => {
    expect(explainCell(cell({ survivor: false, stable: false }))).toMatch(/not trusted/);
  });
});

describe('EdgeTab', () => {
  it('shows the verdict, counts and rows, and filters to survivors', async () => {
    const rows = [cell(), cell({ setup: 'x', label: 'Trend pullback', survivor: false, verdict: 'supportive', stable: true })];
    render(<EdgeTab fetcher={fetcherOf(edge(rows, { tested: 2, looksGood: 2, survivors: 1 }))} />);
    await waitFor(() => screen.getByText('Range breakout'));
    expect(screen.getByText(/1 of 2 setups hold up/)).toBeTruthy();
    expect(screen.getByText('Trend pullback')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Survivors only' }));
    expect(screen.queryByText('Trend pullback')).toBeNull();
  });
  it('treats "no survivors" as a result, not an error', async () => {
    render(<EdgeTab fetcher={fetcherOf(edge([cell({ survivor: false })], { tested: 1, looksGood: 1, survivors: 0 }))} />);
    await waitFor(() => screen.getByText('Range breakout'));
    fireEvent.click(screen.getByRole('button', { name: 'Survivors only' }));
    expect(screen.getByText(/No setup passes the luck test/)).toBeTruthy();
  });
  it('explains a row when it is opened', async () => {
    render(<EdgeTab fetcher={fetcherOf(edge([cell()], { tested: 1, looksGood: 1, survivors: 1 }))} />);
    await waitFor(() => screen.getByText('Range breakout'));
    fireEvent.click(screen.getByText('Range breakout'));
    expect(screen.getByText(/reached their target 50% of the time/)).toBeTruthy();
  });
  it('reports a switched-off scanner honestly', async () => {
    render(<EdgeTab fetcher={fetcherOf({ ok: true, enabled: false, cells: [], pooled: [] })} />);
    await waitFor(() => screen.getByText(/scanner is switched off/));
  });
});

describe('Markets', () => {
  it('describes correlation strength and meaning', () => {
    expect(describePair('XAUUSD', 'BTCUSDT', 0.82)).toMatch(/strongly in the same direction.*one bet/);
    expect(describePair('EURUSD', 'UUP', -0.9)).toMatch(/opposite directions/);
    expect(describePair('USOIL', 'XAUUSD', 0.05)).toMatch(/separate bets/);
    expect(describePair('A', 'B', null)).toMatch(/Not enough shared history/);
  });
  it('renders movers, the heatmap and reads a tapped cell', async () => {
    const body = {
      ok: true, symbols: ['XAUUSD', 'BTCUSDT'], names: { XAUUSD: 'Gold', BTCUSDT: 'Bitcoin' }, matrix: [[1, 0.8], [0.8, 1]],
      highlyRelated: [{ a: 'XAUUSD', b: 'BTCUSDT', r: 0.8, n: 200, meaning: 'Gold and Bitcoin have moved together lately.' }],
      movers: [{ symbol: 'XAUUSD', name: 'Gold', day: 0.6, week: 1.2, stretchAtr: 1.4, stretchWords: 'stretched above its average', speedPercentile: 70, atrPct: 0.2 }],
      dollar: { day: 0.3, inputs: 4, words: 'The dollar is firmer against its peers today.' }, missing: [], window: 'last 10 days of hourly returns', note: 'Not a prediction.',
    };
    render(<MarketsTab fetcher={fetcherOf(body)} />);
    await waitFor(() => screen.getByText('Gold'));
    expect(screen.getByText(/firmer against its peers/)).toBeTruthy();
    fireEvent.click(screen.getAllByRole('gridcell').find((b) => !b.disabled));
    expect(screen.getAllByText(/strongly in the same direction/).length).toBeGreaterThan(0);
  });
  it('waits honestly when there is no history', async () => {
    render(<MarketsTab fetcher={fetcherOf({ ok: true, symbols: [], matrix: [], movers: [], highlyRelated: [], missing: ['XAUUSD'] })} />);
    await waitFor(() => screen.getByText(/Waiting for candle history/));
  });
});
