// Recording closed trades. Pure functions only (no React, no network) so every rule is testable.
//
// Why this matters: an outcome is what feeds the circuit breaker, the symbol loss-streak gate and
// the calibrator. A wrong sign or a missing P&L here silently weakens a risk control, so the form
// is stricter than the API: a WIN must be above zero, a LOSS below zero, and P&L % is required.
// Rule shared with the rest of the UI: an unknown value is "—", never 0.

export const OUTCOMES = ['WIN', 'LOSS', 'BE'];

const DECIMAL = /^[+-]?(\d+\.?\d*|\.\d+)$/; // plain decimals only: no exponent, hex or "Infinity"
const MAX_ABS_PCT = 100; // a trade cannot move the account by more than 100%
const MAX_ABS_R = 100;
const FIRE_ACTIONS = ['LONG', 'SHORT', 'BUY', 'SELL'];

/** Parse what a person typed. `{ value: null }` means "left blank". */
export function parseNumber(text) {
  if (text === null || text === undefined) return { value: null };
  const raw = String(text).trim().replace(',', '.');
  if (raw === '') return { value: null };
  if (!DECIMAL.test(raw)) return { value: null, error: 'Enter a number, e.g. 1.5 or -0.8' };
  const value = Number(raw);
  if (!Number.isFinite(value)) return { value: null, error: 'Enter a number, e.g. 1.5 or -0.8' };
  return { value };
}

function checkAmount(text, outcome, { required, limit, label }) {
  const parsed = parseNumber(text);
  if (parsed.error) return { error: parsed.error };
  if (parsed.value === null) return required ? { error: `${label} is required` } : { value: null };
  const { value } = parsed;
  if (Math.abs(value) > limit) return { error: `${label} must be between -${limit} and ${limit}` };
  if (outcome === 'WIN' && value <= 0) return { error: `${label} must be above 0 for a WIN` };
  if (outcome === 'LOSS' && value >= 0) return { error: `${label} must be below 0 for a LOSS` };
  return { value };
}

/**
 * Validate the form and build the request body.
 * Returns `{ ok: true, payload }` or `{ ok: false, errors: { field: message } }`.
 * Optional fields that were left blank are omitted from the payload, never sent as 0.
 */
export function buildOutcomePayload({ signalId, outcome, pnlPct, pnlR }) {
  const errors = {};
  if (typeof signalId !== 'string' || signalId.trim() === '') errors.signalId = 'No signal selected';
  if (!OUTCOMES.includes(outcome)) errors.outcome = 'Choose WIN, LOSS or BE';

  const pct = checkAmount(pnlPct, outcome, {
    required: outcome === 'WIN' || outcome === 'LOSS', limit: MAX_ABS_PCT, label: 'P&L %',
  });
  if (pct.error) errors.pnlPct = pct.error;
  const r = checkAmount(pnlR, outcome, { required: false, limit: MAX_ABS_R, label: 'R' });
  if (r.error) errors.pnlR = r.error;

  if (Object.keys(errors).length > 0) return { ok: false, errors };
  const payload = { signalId: signalId.trim(), outcome };
  if (pct.value !== null && pct.value !== undefined) payload.pnlPct = pct.value;
  if (r.value !== null && r.value !== undefined) payload.pnlR = r.value;
  return { ok: true, payload };
}

function firstDetail(detail) {
  let text = null;
  if (typeof detail === 'string') text = detail;
  else if (Array.isArray(detail) && detail.length > 0) {
    const d = detail[0];
    text = typeof d === 'string' ? d : (d?.msg || null);
  }
  // The API's validator wraps its message as "Value error, <message>"; the prefix is noise to a person.
  return text ? text.replace(/^value error,\s*/i, '') : null;
}

/** A message a person can act on, from the error `omniFetch` throws. */
export function explainSubmitError(err) {
  if (err?.code === 'AUTH_REQUIRED') return 'Your session expired — sign in again.';
  const detail = firstDetail(err?.detail);
  switch (err?.status) {
    case 409: {
      const stored = detail || 'This outcome is already recorded';
      return `${stored.replace(/[.!?\s]+$/, '')}. Recorded results cannot be changed.`;
    }
    case 422:
      return `The server rejected these values${detail ? `: ${detail}` : '.'}`;
    case 503:
      return 'The server has persistence turned off, so outcomes cannot be stored.';
    default: {
      const msg = String(err?.message || '').trim();
      return /abort|timeout/i.test(msg)
        ? 'The server took too long to answer. It is safe to try again: a repeated report is not counted twice.'
        : `Could not save the outcome${msg ? ` (${msg})` : ''}.`;
    }
  }
}

export const isFireAction = (action) => FIRE_ACTIONS.includes(String(action || '').toUpperCase());

/**
 * Signals that still need a result: fired, saved (has an id) and not yet recorded.
 * Newest first, capped. A signal with no id cannot be reported on, so it is not offered.
 */
export function awaitingOutcome(signals, outcomes, limit = 30) {
  const recorded = new Set((outcomes || []).map((o) => o?.signalId).filter(Boolean));
  return (signals || [])
    .filter((s) => s && s.id && isFireAction(s.action) && !recorded.has(s.id))
    .sort((a, b) => (b.timestamp || 0) - (a.timestamp || 0))
    .slice(0, limit);
}

/** Win rate counts decided trades only (WIN + LOSS); break-even is neither. Unknown is null. */
export function summarize(outcomes) {
  const rows = outcomes || [];
  const count = (kind) => rows.filter((o) => o?.outcome === kind).length;
  const wins = count('WIN');
  const losses = count('LOSS');
  return {
    total: rows.length, wins, losses, breakEven: count('BE'),
    winRate: wins + losses > 0 ? wins / (wins + losses) : null,
  };
}

export const formatSigned = (v, suffix = '') =>
  (v === null || v === undefined || !Number.isFinite(Number(v))
    ? '—'
    : `${Number(v) > 0 ? '+' : ''}${Number(v)}${suffix}`);

/**
 * Epoch ms from a number or an ISO string, or null. The API returns stored times as UTC but
 * without a zone suffix (e.g. "2026-12-05T19:52:36.492000"), which a browser would read as
 * *local* time, so a missing zone is treated as UTC.
 */
export function toMs(value) {
  if (typeof value === 'number') return Number.isFinite(value) && value > 0 ? value : null;
  if (typeof value !== 'string' || value.trim() === '') return null;
  const hasZone = /(z|[+-]\d{2}:?\d{2})$/i.test(value.trim());
  const t = Date.parse(hasZone ? value : `${value.trim()}Z`);
  return Number.isFinite(t) ? t : null;
}

export const formatWhen = (value) => {
  const t = toMs(value);
  return t === null ? '—' : new Date(t).toISOString().slice(5, 16).replace('T', ' ');
};
