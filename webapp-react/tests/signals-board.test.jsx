import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import SignalsWatch, { rankVerdicts } from '../src/components/SignalsWatch.jsx';
import { groupByAge } from '../src/components/ScannerTab.jsx';

afterEach(cleanup);

describe('scanner time bands', () => {
  it('orders newest first and drops empty bands', () => {
    const now = 100 * 3600000;
    const mk = (id, mins) => ({ id, quality: 50, signaledAt: now - mins * 60000 });
    const groups = groupByAge([mk('b', 90), mk('a', 2), mk('c', 600)], now);
    expect(groups.map((g) => g.items.map((o) => o.id))).toEqual([['a'], ['b'], ['c']]);
  });
});

describe('market watch', () => {
  it('puts faults first, then signals, then the closest to the bar', () => {
    const rows = [{ status: 'WAIT', scoreGap: 20 }, { status: 'WAIT', scoreGap: 3 }, { status: 'ERROR' }, { status: 'SIGNAL', scoreGap: 0 }];
    expect(rankVerdicts(rows).map((r) => [r.status, r.scoreGap])).toEqual([['ERROR', undefined], ['SIGNAL', 0], ['WAIT', 3], ['WAIT', 20]]);
  });

  it('says why a market is waiting', async () => {
    const fetcher = vi.fn(async (url) => (url === '/api/verdicts'
      ? { ok: true, verdicts: { XAUUSD: { symbol: 'XAUUSD', status: 'WAIT', lean: 'LONG', score: 61, scoreNeeded: 75, scoreGap: 14, missing: ['score 61 < 75'], at: 0 } } }
      : { opportunities: [] }));
    render(<SignalsWatch fetcher={fetcher} symbols={['XAUUSD']} labelOf={(s) => s} />);
    expect(await screen.findByText('score 61 < 75')).toBeTruthy();
    expect(screen.getByText('▲ Leaning buy').parentElement.textContent).toBe('▲ Leaning buy · score 61 of 75');
    expect(screen.getByText('score 61 < 75')).toBeTruthy();
  });
});
