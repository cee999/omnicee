// Closed trades: report WIN / LOSS / BE (with P&L) for the signals that fired.
// This is what feeds the circuit breaker, the symbol loss-streak gate and the calibrator, so the
// form refuses ambiguous input rather than guessing (see lib/outcomes.js). `request` is App.jsx's
// authenticated fetch, passed in so this component stays testable and has no hidden dependencies.
import { useCallback, useEffect, useState } from 'react';
import {
  OUTCOMES, awaitingOutcome, buildOutcomePayload, explainSubmitError, formatSigned, formatWhen, summarize,
} from '../lib/outcomes.js';

const TONE = { WIN: 'var(--emerald)', LOSS: 'var(--coral)', BE: 'var(--gold)' };
const EMPTY_DRAFT = { outcome: null, pnlPct: '', pnlR: '' };

function AwaitingRow({ signal, onSubmit }) {
  const [draft, setDraft] = useState(EMPTY_DRAFT);
  const [errors, setErrors] = useState({});
  const [state, setState] = useState('idle'); // idle | saving | error
  const [message, setMessage] = useState(null);
  const saving = state === 'saving';
  const set = (patch) => { setDraft((d) => ({ ...d, ...patch })); setErrors({}); setMessage(null); setState('idle'); };

  async function save() {
    const built = buildOutcomePayload({ signalId: signal.id, ...draft });
    if (!built.ok) { setErrors(built.errors); return; }
    setErrors({});
    setState('saving');
    const result = await onSubmit(built.payload);
    if (!result.ok) { setState('error'); setMessage(result.message); }
    // On success the parent moves this signal to the recorded list and this row unmounts.
  }

  const id = `outcome-${signal.id}`;
  return (
    <li className="p-3 rounded border space-y-2" style={{ borderColor: 'var(--border)' }}>
      <div className="font-mono text-[11px] flex flex-wrap items-center gap-x-3 gap-y-1">
        <span style={{ color: 'var(--text)' }}>{signal.symbol}</span>
        <span style={{ color: signal.action === 'LONG' || signal.action === 'BUY' ? 'var(--emerald)' : 'var(--coral)' }}>{signal.action}</span>
        <span style={{ color: 'var(--textFaint)' }}>{formatWhen(signal.timestamp)} UTC</span>
      </div>

      <div role="radiogroup" aria-label={`Result of the ${signal.symbol} ${signal.action} signal`} className="flex gap-1">
        {OUTCOMES.map((o) => (
          <button key={o} type="button" role="radio" aria-checked={draft.outcome === o} disabled={saving}
            onClick={() => set({ outcome: o })}
            className="omni-chip font-mono text-[10px] px-3 py-1 rounded uppercase min-h-[40px]"
            style={draft.outcome === o ? { borderColor: TONE[o], color: TONE[o] } : undefined}>
            {o}
          </button>
        ))}
      </div>
      {errors.outcome && <div role="alert" className="font-mono text-[10px]" style={{ color: 'var(--coral)' }}>{errors.outcome}</div>}

      <div className="flex flex-wrap gap-2">
        <label htmlFor={`${id}-pct`} className="font-mono text-[10px]" style={{ color: 'var(--textDim)' }}>
          P&amp;L % of account
          <input id={`${id}-pct`} type="text" inputMode="decimal" autoComplete="off" value={draft.pnlPct} disabled={saving}
            onChange={(e) => set({ pnlPct: e.target.value })} placeholder={draft.outcome === 'LOSS' ? '-1.0' : '1.5'}
            aria-invalid={Boolean(errors.pnlPct)} aria-describedby={errors.pnlPct ? `${id}-pct-err` : undefined}
            className="block w-28 mt-1 px-2 py-1 rounded border bg-transparent min-h-[40px]" style={{ borderColor: 'var(--border)', color: 'var(--text)' }} />
        </label>
        <label htmlFor={`${id}-r`} className="font-mono text-[10px]" style={{ color: 'var(--textDim)' }}>
          R multiple (optional)
          <input id={`${id}-r`} type="text" inputMode="decimal" autoComplete="off" value={draft.pnlR} disabled={saving}
            onChange={(e) => set({ pnlR: e.target.value })} placeholder="2.0"
            aria-invalid={Boolean(errors.pnlR)} aria-describedby={errors.pnlR ? `${id}-r-err` : undefined}
            className="block w-28 mt-1 px-2 py-1 rounded border bg-transparent min-h-[40px]" style={{ borderColor: 'var(--border)', color: 'var(--text)' }} />
        </label>
        <button type="button" onClick={save} disabled={saving}
          className="omni-chip font-mono text-[10px] px-4 py-1 rounded uppercase min-h-[40px] self-end">
          {saving ? 'Saving…' : 'Record'}
        </button>
      </div>
      {errors.pnlPct && <div id={`${id}-pct-err`} role="alert" className="font-mono text-[10px]" style={{ color: 'var(--coral)' }}>{errors.pnlPct}</div>}
      {errors.pnlR && <div id={`${id}-r-err`} role="alert" className="font-mono text-[10px]" style={{ color: 'var(--coral)' }}>{errors.pnlR}</div>}
      {message && <div role="alert" className="font-mono text-[10px]" style={{ color: 'var(--coral)' }}>{message}</div>}
    </li>
  );
}

export function OutcomesSection({ signals, request, enabled = true }) {
  const [outcomes, setOutcomes] = useState(null); // null = not loaded yet; never shown as "none"
  const [loadError, setLoadError] = useState(null);
  const [notice, setNotice] = useState(null);

  const load = useCallback(async () => {
    try {
      const res = await request('/api/outcomes?limit=200');
      setOutcomes(Array.isArray(res?.outcomes) ? res.outcomes : []);
      setLoadError(null);
    } catch (err) {
      setLoadError(explainSubmitError(err));
    }
  }, [request]);

  useEffect(() => { if (enabled) load(); }, [enabled, load]);

  const submit = useCallback(async (payload) => {
    try {
      const res = await request('/api/outcomes', 12000, { method: 'POST', body: payload });
      if (!res?.ok || !res.outcome) return { ok: false, message: 'The server could not store the outcome. Nothing was recorded — try again.' };
      setOutcomes((prev) => [res.outcome, ...(prev || []).filter((o) => o.signalId !== payload.signalId)]);
      setNotice(res.warning || (res.duplicate ? 'That result was already recorded; it was not counted twice.' : null));
      return { ok: true };
    } catch (err) {
      if (err?.status === 409) load(); // someone recorded it first: show the stored result
      return { ok: false, message: explainSubmitError(err) };
    }
  }, [request, load]);

  if (!enabled) return null;

  const waiting = outcomes ? awaitingOutcome(signals, outcomes) : [];
  const stats = outcomes ? summarize(outcomes) : null;

  return (
    <section className="space-y-2" aria-label="Closed trades">
      <div className="font-mono text-[11px] uppercase tracking-wider" style={{ color: 'var(--textDim)' }}>Closed trades</div>
      <p className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>
        Report how each signal ended. These results drive the loss limits, the loss-streak gate and the calibration; a P&amp;L % is required for a win or a loss.
      </p>

      {loadError && <div role="alert" className="font-mono text-[10px]" style={{ color: 'var(--coral)' }}>Could not load recorded outcomes — {loadError}</div>}
      {notice && <div role="status" className="font-mono text-[10px]" style={{ color: 'var(--gold)' }}>{notice}</div>}
      {!outcomes && !loadError && <div className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>Loading outcomes…</div>}

      {stats && (
        <div className="font-mono text-[10px]" style={{ color: 'var(--textDim)' }}>
          {stats.total} recorded · {stats.wins}W {stats.losses}L {stats.breakEven}BE · win rate {stats.winRate === null ? '—' : `${Math.round(stats.winRate * 100)}%`}
        </div>
      )}

      {outcomes && (
        waiting.length === 0
          ? <div className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>No fired signals are waiting for a result.</div>
          : (
            <ul className="space-y-2" aria-label="Signals waiting for a result">
              {waiting.map((s) => <AwaitingRow key={s.id} signal={s} onSubmit={submit} />)}
            </ul>
          )
      )}

      {outcomes && outcomes.length > 0 && (
        <ul className="font-mono text-[10px] space-y-0.5" aria-label="Recorded results">
          {outcomes.slice(0, 10).map((o) => (
            <li key={o.signalId || `${o.patternKey}-${o.closedAt}`} className="flex gap-3" style={{ color: 'var(--textDim)' }}>
              <span style={{ color: TONE[o.outcome] || 'var(--textFaint)' }}>{o.outcome || '—'}</span>
              <span>{o.symbol || '—'}</span>
              <span>{formatSigned(o.pnlPct, '%')}</span>
              <span style={{ color: 'var(--textFaint)' }}>{formatWhen(o.closedAt)} UTC</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
