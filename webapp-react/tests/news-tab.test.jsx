import React from 'react';
import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import NewsTab, { newsRisk, inScope, ago } from '../src/components/NewsTab.jsx';

afterEach(cleanup);
const NOW = 1_800_000_000_000;
const item = (o = {}) => ({
  id: Math.random().toString(36).slice(2), headline: 'Gold holds near highs', summary: 'Bullion steadied.', source: 'FXStreet',
  url: 'https://example.com/a', datetime: NOW - 5 * 60_000, category: 'commodity', markets: ['XAUUSD'], impact: 'low', tone: 'neutral', score: 1, ...o,
});
const wire = (items, over = {}) => ({ items, meta: { asOf: NOW - 20_000, live: 12, total: 15, stale: false }, loading: false, error: null, fresh: {}, refresh: vi.fn(), ...over });

describe('news helpers', () => {
  it('formats ages compactly', () => {
    expect(ago(NOW - 10_000, NOW)).toBe('just now');
    expect(ago(NOW - 5 * 60_000, NOW)).toBe('5m');
    expect(ago(NOW - 3 * 3600_000, NOW)).toBe('3h');
    expect(ago(NOW - 2 * 86400_000, NOW)).toBe('2d');
  });
  it('newsRisk counts only recent headlines for that market', () => {
    const items = [item({ impact: 'high', tone: 'negative' }), item({ datetime: NOW - 5 * 3600_000 }), item({ markets: ['BTCUSDT'] })];
    const r = newsRisk(items, 'XAUUSD', NOW);
    expect(r.total).toBe(1);
    expect(r.high).toBe(1);
    expect(r.tone).toBe(-1);
  });
  it('scopes by category or tagged market', () => {
    expect(inScope(item({ category: 'markets', markets: ['EURUSD'] }), 'forex')).toBe(true);
    expect(inScope(item({ category: 'crypto', markets: [] }), 'crypto')).toBe(true);
    expect(inScope(item({ category: 'crypto', markets: [] }), 'forex')).toBe(false);
  });
});

describe('NewsTab', () => {
  it('shows live status, headlines and expands a story', () => {
    render(<NewsTab wire={wire([item()])} now={NOW} />);
    expect(screen.getByText(/12\/15 sources/)).toBeTruthy();
    fireEvent.click(screen.getByText('Gold holds near highs'));
    expect(screen.getByText('Bullion steadied.')).toBeTruthy();
    expect(screen.getByRole('link', { name: /Read at FXStreet/ }).getAttribute('rel')).toMatch(/noopener/);
  });
  it('never renders a non-http link from a feed', () => {
    render(<NewsTab wire={wire([item({ url: 'javascript:alert(1)' })])} now={NOW} />);
    fireEvent.click(screen.getByText('Gold holds near highs'));
    expect(screen.queryByRole('link')).toBeNull();
  });
  it('filters by scope and by high impact', () => {
    const items = [item({ headline: 'Bitcoin ETF inflows jump', category: 'crypto', markets: ['BTCUSDT'], impact: 'high' }),
      item({ headline: 'Gold quiet', category: 'commodity' })];
    render(<NewsTab wire={wire(items)} now={NOW} />);
    fireEvent.click(screen.getByRole('button', { name: 'Crypto' }));
    expect(screen.queryByText('Gold quiet')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'All' }));
    fireEvent.click(screen.getByRole('button', { name: 'High impact only' }));
    expect(screen.queryByText('Gold quiet')).toBeNull();
    expect(screen.getAllByText('Bitcoin ETF inflows jump').length).toBeGreaterThan(0);
  });
  it('surfaces a breaking strip for recent high-impact items', () => {
    render(<NewsTab wire={wire([item({ headline: 'Fed surprises with cut', impact: 'high', markets: ['UUP'], category: 'macro' })])} now={NOW} />);
    expect(screen.getByText(/Breaking/)).toBeTruthy();
  });
  it('says so when the server cannot reach any source', () => {
    render(<NewsTab wire={wire([], { meta: { asOf: NOW, live: 0, total: 15, stale: false } })} now={NOW} />);
    expect(screen.getByText(/cannot reach any news source/)).toBeTruthy();
  });
  it('shows an error with retry when the request failed and nothing is cached', () => {
    const w = wire([], { error: 'HTTP 502', meta: null });
    render(<NewsTab wire={w} now={NOW} />);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(w.refresh).toHaveBeenCalled();
  });
});
