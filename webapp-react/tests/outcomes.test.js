import { describe, expect, it } from 'vitest';
import {
  awaitingOutcome, buildOutcomePayload, explainSubmitError, formatSigned, formatWhen,
  isFireAction, parseNumber, summarize, toMs,
} from '../src/lib/outcomes.js';

describe('parseNumber', () => {
  it.each([['1.5', 1.5], ['-0.8', -0.8], ['+2', 2], ['  3 ', 3], ['.5', 0.5], ['5.', 5], ['1,5', 1.5], ['-1,25', -1.25], [7, 7]])(
    'reads %j as %j', (text, value) => expect(parseNumber(text)).toEqual({ value }));

  it.each([['', null], ['   ', null], [null, null], [undefined, null]])(
    'treats %j as left blank', (text) => expect(parseNumber(text)).toEqual({ value: null }));

  it.each(['abc', '1.2.3', '1e3', '0x10', 'Infinity', 'NaN', '--1', '1 2', '1%', '$5', '١٢'])(
    'refuses %j', (text) => {
      const r = parseNumber(text);
      expect(r.value).toBeNull();
      expect(r.error).toMatch(/Enter a number/);
    });
});

describe('buildOutcomePayload', () => {
  const ok = (input) => buildOutcomePayload({ signalId: 's1', ...input });

  it('builds a WIN and a LOSS with their P&L', () => {
    expect(ok({ outcome: 'WIN', pnlPct: '1.5' })).toEqual({ ok: true, payload: { signalId: 's1', outcome: 'WIN', pnlPct: 1.5 } });
    expect(ok({ outcome: 'LOSS', pnlPct: '-0,8', pnlR: '-1' })).toEqual({
      ok: true, payload: { signalId: 's1', outcome: 'LOSS', pnlPct: -0.8, pnlR: -1 },
    });
  });

  it('omits what was left blank instead of sending 0', () => {
    const { payload } = ok({ outcome: 'WIN', pnlPct: '2', pnlR: '' });
    expect('pnlR' in payload).toBe(false);
    const be = ok({ outcome: 'BE', pnlPct: '', pnlR: '' });
    expect(be).toEqual({ ok: true, payload: { signalId: 's1', outcome: 'BE' } });
  });

  it('break-even may carry a small P&L of either sign', () => {
    expect(ok({ outcome: 'BE', pnlPct: '-0.05' }).payload.pnlPct).toBe(-0.05);
    expect(ok({ outcome: 'BE', pnlPct: '0.05' }).payload.pnlPct).toBe(0.05);
  });

  it.each(['WIN', 'LOSS'])('requires a P&L % for a %s (the loss limits need it)', (outcome) => {
    expect(ok({ outcome, pnlPct: '' })).toEqual({ ok: false, errors: { pnlPct: 'P&L % is required' } });
  });

  it('refuses a result that contradicts its sign', () => {
    expect(ok({ outcome: 'LOSS', pnlPct: '1' }).errors.pnlPct).toBe('P&L % must be below 0 for a LOSS');
    expect(ok({ outcome: 'WIN', pnlPct: '-1' }).errors.pnlPct).toBe('P&L % must be above 0 for a WIN');
    expect(ok({ outcome: 'WIN', pnlPct: '2', pnlR: '-1' }).errors.pnlR).toBe('R must be above 0 for a WIN');
    expect(ok({ outcome: 'LOSS', pnlPct: '-2', pnlR: '1' }).errors.pnlR).toBe('R must be below 0 for a LOSS');
  });

  it('is stricter than the API: zero is break-even, not a win or a loss', () => {
    expect(ok({ outcome: 'WIN', pnlPct: '0' }).ok).toBe(false);
    expect(ok({ outcome: 'LOSS', pnlPct: '0' }).ok).toBe(false);
    expect(ok({ outcome: 'BE', pnlPct: '0' }).ok).toBe(true);
  });

  it('refuses impossible magnitudes', () => {
    expect(ok({ outcome: 'WIN', pnlPct: '100.01' }).errors.pnlPct).toMatch(/between -100 and 100/);
    expect(ok({ outcome: 'LOSS', pnlPct: '-100.01' }).errors.pnlPct).toMatch(/between -100 and 100/);
    expect(ok({ outcome: 'WIN', pnlPct: '100' }).ok).toBe(true);
    expect(ok({ outcome: 'LOSS', pnlPct: '-100' }).ok).toBe(true);
    expect(ok({ outcome: 'WIN', pnlPct: '5', pnlR: '101' }).errors.pnlR).toMatch(/between -100 and 100/);
  });

  it('refuses text that is not a number', () => {
    expect(ok({ outcome: 'WIN', pnlPct: 'abc' }).errors.pnlPct).toMatch(/Enter a number/);
    expect(ok({ outcome: 'WIN', pnlPct: '1', pnlR: 'x' }).errors.pnlR).toMatch(/Enter a number/);
  });

  it('needs a signal and a result', () => {
    expect(buildOutcomePayload({ signalId: '', outcome: 'WIN', pnlPct: '1' }).errors.signalId).toBeDefined();
    expect(buildOutcomePayload({ signalId: '   ', outcome: 'WIN', pnlPct: '1' }).errors.signalId).toBeDefined();
    expect(buildOutcomePayload({ outcome: 'WIN', pnlPct: '1' }).errors.signalId).toBeDefined();
    expect(ok({ outcome: null, pnlPct: '1' }).errors.outcome).toBeDefined();
    expect(ok({ outcome: 'MAYBE', pnlPct: '1' }).errors.outcome).toBeDefined();
  });

  it('reports every problem at once', () => {
    expect(Object.keys(buildOutcomePayload({ signalId: '', outcome: 'WIN', pnlPct: 'x', pnlR: 'y' }).errors).sort())
      .toEqual(['pnlPct', 'pnlR', 'signalId']);
  });

  it('trims the signal id', () => {
    expect(buildOutcomePayload({ signalId: '  s9 ', outcome: 'BE' }).payload.signalId).toBe('s9');
  });
});

describe('explainSubmitError', () => {
  it('explains a conflict with the stored result', () => {
    const msg = explainSubmitError({ status: 409, detail: 'outcome for s1 is already recorded as LOSS' });
    expect(msg).toBe('outcome for s1 is already recorded as LOSS. Recorded results cannot be changed.');
  });

  it('never doubles the punctuation, whatever the server sends', () => {
    expect(explainSubmitError({ status: 409, detail: 'Already recorded.' })).toBe('Already recorded. Recorded results cannot be changed.');
    expect(explainSubmitError({ status: 409, detail: 'Already recorded!  ' })).toBe('Already recorded. Recorded results cannot be changed.');
    expect(explainSubmitError({ status: 409 })).toBe('This outcome is already recorded. Recorded results cannot be changed.');
  });

  it('passes the server reason for a rejected value', () => {
    expect(explainSubmitError({ status: 422, detail: 'pnlPct is positive (1) but the outcome is LOSS' }))
      .toBe('The server rejected these values: pnlPct is positive (1) but the outcome is LOSS');
    expect(explainSubmitError({ status: 422, detail: [{ msg: 'bad value' }] })).toContain('bad value');
    expect(explainSubmitError({ status: 422, detail: [{ loc: ['body'], msg: 'Value error, pnlPct is positive (1.2) but the outcome is LOSS' }] }))
      .toBe('The server rejected these values: pnlPct is positive (1.2) but the outcome is LOSS');
    expect(explainSubmitError({ status: 422 })).toBe('The server rejected these values.');
  });

  it('says what a 503 and an expired session mean', () => {
    expect(explainSubmitError({ status: 503 })).toMatch(/persistence turned off/);
    expect(explainSubmitError({ code: 'AUTH_REQUIRED', message: 'AUTH_REQUIRED' })).toMatch(/sign in again/);
  });

  it('tells the person a retry is safe after a timeout', () => {
    expect(explainSubmitError(new Error('The operation was aborted'))).toMatch(/safe to try again/);
    expect(explainSubmitError(new Error('timeout'))).toMatch(/safe to try again/);
  });

  it('falls back to a plain message and never throws on odd input', () => {
    expect(explainSubmitError(new Error('HTTP 500'))).toBe('Could not save the outcome (HTTP 500).');
    expect(explainSubmitError(null)).toBe('Could not save the outcome.');
    expect(explainSubmitError(undefined)).toBe('Could not save the outcome.');
  });
});

describe('awaitingOutcome', () => {
  const sig = (id, action, timestamp, extra = {}) => ({ id, symbol: 'EURUSD', action, timestamp, ...extra });

  it('offers fired signals that have no result yet, newest first', () => {
    const signals = [sig('a', 'LONG', 1), sig('b', 'SHORT', 3), sig('c', 'WAIT', 5), sig('d', 'BUY', 2)];
    expect(awaitingOutcome(signals, []).map((s) => s.id)).toEqual(['b', 'd', 'a']);
  });

  it('drops signals that already have a result', () => {
    const signals = [sig('a', 'LONG', 1), sig('b', 'LONG', 2)];
    expect(awaitingOutcome(signals, [{ signalId: 'a', outcome: 'WIN' }]).map((s) => s.id)).toEqual(['b']);
  });

  it('cannot offer a signal that has no id', () => {
    expect(awaitingOutcome([sig(undefined, 'LONG', 1), sig('', 'LONG', 2), null], [])).toEqual([]);
  });

  it('is case-insensitive about the action and tolerant of missing lists', () => {
    expect(awaitingOutcome([sig('a', 'long', 1)], null)).toHaveLength(1);
    expect(awaitingOutcome(null, null)).toEqual([]);
    expect(awaitingOutcome(undefined, undefined)).toEqual([]);
  });

  it('caps the list', () => {
    const many = Array.from({ length: 50 }, (_, i) => sig(`s${i}`, 'LONG', i));
    expect(awaitingOutcome(many, [])).toHaveLength(30);
    expect(awaitingOutcome(many, [], 5).map((s) => s.id)).toEqual(['s49', 's48', 's47', 's46', 's45']);
  });

  it('does not mutate its input', () => {
    const signals = [sig('a', 'LONG', 1), sig('b', 'LONG', 2)];
    awaitingOutcome(signals, []);
    expect(signals.map((s) => s.id)).toEqual(['a', 'b']);
  });
});

describe('isFireAction', () => {
  it.each(['LONG', 'SHORT', 'BUY', 'SELL', 'long'])('%s fires', (a) => expect(isFireAction(a)).toBe(true));
  it.each(['WAIT', '', null, undefined, 'FLAT'])('%j does not', (a) => expect(isFireAction(a)).toBe(false));
});

describe('summarize', () => {
  it('counts results and reports the win rate over decided trades only', () => {
    const rows = [{ outcome: 'WIN' }, { outcome: 'WIN' }, { outcome: 'LOSS' }, { outcome: 'BE' }, { outcome: 'BE' }];
    expect(summarize(rows)).toEqual({ total: 5, wins: 2, losses: 1, breakEven: 2, winRate: 2 / 3 });
  });

  it('has no win rate until there is a decided trade (unknown, not 0%)', () => {
    expect(summarize([]).winRate).toBeNull();
    expect(summarize([{ outcome: 'BE' }]).winRate).toBeNull();
    expect(summarize(null)).toEqual({ total: 0, wins: 0, losses: 0, breakEven: 0, winRate: null });
  });

  it('a 100% win rate is a real number, not "unknown"', () => {
    expect(summarize([{ outcome: 'WIN' }]).winRate).toBe(1);
    expect(summarize([{ outcome: 'LOSS' }]).winRate).toBe(0);
  });
});

describe('formatting', () => {
  it('shows unknown as a dash, never 0', () => {
    for (const v of [null, undefined, 'x', NaN, Infinity]) expect(formatSigned(v, '%')).toBe('—');
  });

  it('signs positives and keeps real zeros', () => {
    expect(formatSigned(1.5, '%')).toBe('+1.5%');
    expect(formatSigned(-2, '%')).toBe('-2%');
    expect(formatSigned(0, '%')).toBe('0%');
    expect(formatSigned('3')).toBe('+3');
  });
});

describe('time handling', () => {
  it('reads a zone-less server time as UTC (the API omits the suffix)', () => {
    expect(toMs('2026-12-05T19:52:36.492000')).toBe(Date.UTC(2026, 11, 5, 19, 52, 36, 492));
    expect(toMs('2026-12-05T19:52:36Z')).toBe(Date.UTC(2026, 11, 5, 19, 52, 36));
    expect(toMs('2026-12-05T21:52:36+02:00')).toBe(Date.UTC(2026, 11, 5, 19, 52, 36));
  });

  it('accepts epoch milliseconds and refuses nonsense', () => {
    expect(toMs(1796500000000)).toBe(1796500000000);
    for (const v of [0, -5, NaN, null, undefined, '', '   ', 'garbage', {}]) expect(toMs(v)).toBeNull();
  });

  it('formats in UTC whatever the machine timezone is', () => {
    expect(formatWhen('2026-12-05T19:52:36.492000')).toBe('12-05 19:52');
    expect(formatWhen(Date.UTC(2026, 0, 2, 3, 4))).toBe('01-02 03:04');
    expect(formatWhen(null)).toBe('—');
    expect(formatWhen('garbage')).toBe('—');
  });
});
