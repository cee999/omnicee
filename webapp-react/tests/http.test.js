import { describe, expect, it } from 'vitest';
import { errorForResponse } from '../src/lib/http.js';

const response = (status, body) => ({
  status,
  json: async () => { if (body === undefined) throw new SyntaxError('no body'); return body; },
});

describe('errorForResponse', () => {
  it('keeps the status and the server detail', async () => {
    const err = await errorForResponse(response(422, { detail: 'pnlPct is positive (1) but the outcome is LOSS' }));
    expect(err).toBeInstanceOf(Error);
    expect(err.status).toBe(422);
    expect(err.detail).toBe('pnlPct is positive (1) but the outcome is LOSS');
  });

  it('keeps the message as "HTTP <status>" so existing matching code still works', async () => {
    for (const status of [400, 404, 409, 422, 429, 500, 503]) {
      expect((await errorForResponse(response(status, {}))).message).toBe(`HTTP ${status}`);
    }
  });

  it('marks only 409 and 429 as soft', async () => {
    expect((await errorForResponse(response(409, { detail: 'x' }))).soft).toBe(true);
    expect((await errorForResponse(response(429, {}))).soft).toBe(true);
    for (const status of [400, 401, 403, 404, 422, 500, 502, 503]) {
      expect((await errorForResponse(response(status, {}))).soft).toBeUndefined();
    }
  });

  it('carries a 409 detail even though the error is soft', async () => {
    const err = await errorForResponse(response(409, { detail: 'outcome for s1 is already recorded as WIN' }));
    expect(err.soft).toBe(true);
    expect(err.detail).toBe('outcome for s1 is already recorded as WIN');
  });

  it('copes with a missing, non-JSON or detail-less body', async () => {
    expect((await errorForResponse(response(500))).detail).toBeNull();
    expect((await errorForResponse(response(500, {}))).detail).toBeNull();
    expect((await errorForResponse(response(500, null))).detail).toBeNull();
    expect((await errorForResponse({ status: 502, json: async () => { throw new Error('boom'); } })).detail).toBeNull();
  });

  it('keeps a structured (validation) detail intact', async () => {
    const detail = [{ loc: ['body', 'pnlPct'], msg: 'bad' }];
    expect((await errorForResponse(response(422, { detail }))).detail).toEqual(detail);
  });
});
