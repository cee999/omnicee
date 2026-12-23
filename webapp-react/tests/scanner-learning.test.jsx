import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import ScannerResults from '../src/components/ScannerResults.jsx';
import { marketStory } from '../src/components/ScannerTab.jsx';

afterEach(cleanup);

describe('market story', () => {
  it('states disagreement and does not invent a trend', () => {
    const story = marketStory({ H1: { trend: 'DOWN', rsi: 25 }, H4: { trend: 'UP', rsi: 55 } });
    expect(story[0]).toBe('Timeframes disagree: up on H4, down on H1.');
    expect(story[1]).toContain('RSI 25');
    expect(marketStory({})).toEqual(['Not enough price history to read this market yet.']);
  });
});

describe('scanner results', () => {
  it('shows what is marked down and what is being followed', async () => {
    const fetcher = vi.fn(async () => ({ record: { n: 25, open: 1, muted: ['range breakout H1'], recent: [] }, watching: [
      { id: 'a', symbol: 'EURUSD', timeframe: 'H1', setupLabel: 'Range breakout', direction: 'BUY', nowR: 0.4 }] }));
    render(<ScannerResults fetcher={fetcher} />);
    expect(await screen.findByText(/Marked down for losing: range breakout H1/)).toBeTruthy();
    expect(screen.getByText('now +0.40R')).toBeTruthy();
  });
});
