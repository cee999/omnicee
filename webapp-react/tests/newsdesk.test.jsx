import React from 'react';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, cleanup, act, within } from '@testing-library/react';
import NewsDesk from '../src/components/NewsDesk.jsx';

const NOW = Date.now();
const MIN = 60000;
const setWide = (w) => { window.matchMedia = (q) => ({ matches: w && q.includes('1100'), media: q, addEventListener() {}, removeEventListener() {} }); };
beforeEach(() => setWide(false));
afterEach(() => { cleanup(); vi.useRealTimers(); });

const story = (o) => ({ id: 's', headline: 'x', summary: '', category: 'macro', tags: [], assets: [], impact: { score: 40, level: 'MEDIUM' },
  tone: { score: 0, label: 'neutral' }, publishedAt: NOW - 5 * MIN, updatedAt: NOW - 5 * MIN, ageMin: 5, nSources: 1, rank: 50, breaking: false,
  sources: [{ id: 'cnbc', name: 'CNBC', url: 'https://cnbc.example/a', time: NOW - 5 * MIN }], ...o });
const base = () => ({
  ok: true, enabled: true, now: NOW, count: 4,
  stories: [
    story({ id: 'fed', headline: 'Fed raises interest rates by 25 basis points', category: 'macro', assets: ['UUP'], impact: { score: 80, level: 'HIGH' }, nSources: 2, rank: 120, breaking: true,
      tone: { score: -0.5, label: 'negative' }, summary: 'The Federal Reserve lifted rates as inflation remains stubborn across the economy and labour markets stay tight for longer.',
      sources: [{ id: 'fed', name: 'Federal Reserve', url: 'https://fed.example/1', time: NOW - 6 * MIN }, { id: 'cnbc', name: 'CNBC', url: 'https://cnbc.example/1', time: NOW - 4 * MIN }] }),
    story({ id: 'btc', headline: 'Bitcoin surges to record high on ETF inflows', category: 'crypto', assets: ['BTCUSDT'], impact: { score: 60, level: 'HIGH' }, rank: 90, tone: { score: 1, label: 'positive' }, publishedAt: NOW - 30 * MIN }),
    story({ id: 'eur', headline: 'Euro edges up before ECB speech', category: 'forex', assets: ['EURUSD'], impact: { score: 35, level: 'MEDIUM' }, rank: 60 }),
    story({ id: 'bad', headline: 'Link with hostile scheme', category: 'forex', impact: { score: 10, level: 'LOW' }, rank: 10, sources: [{ id: 'x', name: 'Shady', url: 'javascript:alert(1)', time: NOW }] }),
  ],
  breaking: [{ id: 'fed', headline: 'Fed raises interest rates by 25 basis points', publishedAt: NOW - 6 * MIN, sources: [{ name: 'Federal Reserve', url: 'https://fed.example/1' }] }],
  pulse: { market: { n: 4, tone: 0.1, label: 'neutral' }, assets: {
    UUP: { n: 1, high: 1, tone: -0.5, label: 'negative' }, BTCUSDT: { n: 1, high: 1, tone: 1, label: 'positive' }, EURUSD: { n: 1, high: 0, tone: 0, label: 'neutral' }, XAUUSD: { n: 0, high: 0, tone: 0, label: 'neutral' } } },
  status: { live: 2, total: 3, sources: { fed: { name: 'Federal Reserve', ok: true, items: 5, lastOk: NOW - MIN }, cnbc: { name: 'CNBC', ok: true, items: 9, lastOk: NOW - MIN }, fxs: { name: 'FXStreet', ok: false, lastError: 'HTTP 403' } } },
  calendar: [{ name: 'Non-Farm Payrolls', currency: 'USD', time: NOW + 95 * MIN, impact: 'high', forecast: '180K', previous: '150K', actual: null },
    { name: 'CPI', currency: 'EUR', time: NOW - 10 * MIN, impact: 'medium', forecast: '2.1%', previous: '2.0%', actual: '2.2%' }],
  crypto: { fearGreed: { value: 72, label: 'Greed' }, global: { btcDominance: 54.3, totalMarketCapUsd: 3.4e12, marketCapChange24h: 2.5 } },
});
const mount = (d = base(), extra = {}) => render(<NewsDesk fetcher={vi.fn(async () => d)} labelOf={(s) => s} now={NOW} {...extra} />);

describe('NewsDesk', () => {
  it('ranks stories, shows confirmation, tone and affected markets', async () => {
    mount();
    await waitFor(() => screen.getByText('Fed raises interest rates by 25 basis points', { selector: 'h3 a' }));
    expect(screen.getByText('Confirmed by 2 outlets')).toBeTruthy();
    const headlines = screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent);
    expect(headlines[0]).toMatch(/^Fed raises/) && expect(headlines.indexOf('Euro edges up before ECB speech')).toBeGreaterThan(1);
    expect(screen.getAllByText('BREAKING').length).toBeGreaterThan(0);
    expect(screen.getByText(/30 stories|4 stories from 2 live sources/)).toBeTruthy();
  });

  it('only ever links to http(s) URLs', async () => {
    mount();
    await waitFor(() => screen.getByText('Link with hostile scheme'));
    const h = screen.getByText('Link with hostile scheme');
    expect(h.closest('a')).toBeNull();                                           // javascript: URL is not rendered as a link
    const real = screen.getByText('Fed raises interest rates by 25 basis points', { selector: 'h3 a' });
    expect(real.getAttribute('href')).toBe('https://fed.example/1');
    expect(real.getAttribute('rel')).toMatch(/noopener/) && expect(real.getAttribute('target')).toBe('_blank');
  });

  it('filters by category, impact, market pulse chip and search', async () => {
    mount();
    await waitFor(() => screen.getByText(/Bitcoin surges/));
    fireEvent.click(screen.getByRole('tab', { name: /^Crypto/ }));
    expect(screen.queryByText(/Fed raises interest rates by 25 basis points/, { selector: 'h3' })).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: /^All/ }));
    fireEvent.click(screen.getByRole('button', { name: 'High' }));
    await waitFor(() => expect(screen.queryByText('Euro edges up before ECB speech')).toBeNull());
    fireEvent.click(screen.getByRole('button', { name: 'All' }));
    fireEvent.click(within(screen.getByRole('list', { name: /News pulse/ })).getByText('EURUSD'));
    await waitFor(() => expect(screen.queryByText(/Bitcoin surges/)).toBeNull());
    expect(screen.getByText(/Showing EURUSD only/)).toBeTruthy();
    fireEvent.click(screen.getByText(/Showing EURUSD only/));
    fireEvent.change(screen.getByLabelText('Search headlines'), { target: { value: 'bitcoin' } });
    await waitFor(() => expect(screen.getAllByRole('heading', { level: 3 })).toHaveLength(1));
  });

  it('phone: calendar and crypto context live on their own view; desktop shows them beside the stream', async () => {
    mount();
    fireEvent.click(await screen.findByRole('tab', { name: 'Calendar' }));
    const cal = await screen.findByRole('region', { name: 'Economic calendar' });
    expect(within(cal).getByText('in 1h 35m')).toBeTruthy();
    expect(within(cal).getByText('live now')).toBeTruthy();                       // released 10 minutes ago
    expect(within(cal).getByText(/forecast 180K · previous 150K/)).toBeTruthy();
    expect(screen.getByText('72 · Greed')).toBeTruthy();
    expect(screen.getByText('54.3%')).toBeTruthy();
    const src = screen.getByRole('region', { name: 'Source health' });
    expect(within(src).getByText('2 of 3 live')).toBeTruthy();
    expect(within(src).getByText('HTTP 403')).toBeTruthy();                       // failing source is shown, not hidden
    cleanup();
    setWide(true);
    mount();
    await waitFor(() => screen.getByRole('region', { name: 'Economic calendar' }));
    expect(screen.getByRole('region', { name: 'News stream' })).toBeTruthy();
    expect(screen.queryByRole('tab', { name: 'Calendar' })).toBeNull();
  });

  it('announces a breaking story that arrives after the first load', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const first = base();
    const second = { ...base(), breaking: [...base().breaking, { id: 'new', headline: 'ECB emergency rate decision', publishedAt: NOW, sources: [{ name: 'ECB', url: 'https://ecb.example' }] }] };
    let n = 0;
    render(<NewsDesk fetcher={vi.fn(async () => (++n === 1 ? first : second))} now={NOW} />);
    await waitFor(() => screen.getByText(/Bitcoin surges/));
    expect(screen.queryByRole('status')).toBeNull();
    await act(async () => { vi.advanceTimersByTime(31000); });
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/Breaking: ECB emergency rate decision/));
  });

  it('explains an empty desk and shows errors instead of a blank page', async () => {
    mount({ ...base(), stories: [], count: 0 });
    await waitFor(() => expect(screen.getByText(/No stories yet/)).toBeTruthy());
    cleanup();
    render(<NewsDesk fetcher={vi.fn(async () => { throw new Error('offline'); })} now={NOW} />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/offline/));
  });
});
