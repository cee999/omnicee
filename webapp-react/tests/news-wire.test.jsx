import { describe, it, expect, vi, afterEach } from 'vitest';
import { renderHook, waitFor, cleanup } from '@testing-library/react';
import { newsRisk, useNewsWire } from '../src/lib/newsWire.js';

afterEach(cleanup);
const NOW = 1_800_000_000_000;
const item = (o = {}) => ({
  id: Math.random().toString(36).slice(2), datetime: NOW - 5 * 60_000, markets: ['XAUUSD'], impact: 'low', tone: 'neutral', ...o,
});

describe('news wire', () => {
  it('newsRisk counts only recent headlines for that market', () => {
    const items = [item({ impact: 'high', tone: 'negative' }), item({ datetime: NOW - 5 * 3600_000 }), item({ markets: ['BTCUSDT'] })];
    const r = newsRisk(items, 'XAUUSD', NOW);
    expect([r.total, r.high, r.tone]).toEqual([1, 1, -1]);
  });
  it('loads headlines, and does not ask at all while disabled', async () => {
    const fetcher = vi.fn().mockResolvedValue({ ok: true, news: [item()] });
    renderHook(() => useNewsWire(fetcher, { enabled: false }));
    expect(fetcher).not.toHaveBeenCalled();
    const { result } = renderHook(() => useNewsWire(fetcher));
    await waitFor(() => expect(result.current.items).toHaveLength(1));
  });
});
