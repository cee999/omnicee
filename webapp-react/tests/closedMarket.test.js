import { describe, expect, it } from 'vitest';
import { buildLedger, headline, rowSummary } from '../src/lib/explain';

describe('closed markets on Home', () => {
  const rows = buildLedger({ symbols: ['XAUUSD'], verdicts: { XAUUSD: { status: 'CLOSED', lean: 'NEUTRAL' } } });
  it('says closed and shows no lean', () => {
    expect([rows[0].verdict, rows[0].lean, rows[0].side]).toEqual(['closed', null, null]);
    expect(rowSummary(rows[0])).toMatch(/Market closed/);
    expect(headline(rows)).toBe('Markets are closed.');
  });
});

describe('ended signals', () => {
  it('are not counted as live while the engine warms up', () => {
    const [row] = buildLedger({ symbols: ['BTCUSDT'], signals: [{ symbol: 'BTCUSDT', action: 'SELL', open: false }] });
    expect(row.verdict).toBe('pending');
  });
});
