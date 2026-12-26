import React, { useEffect, useState } from 'react';
import './signals-watch.css';
import { isClose, leanOf, LEAN_TEXT } from '../lib/explain.js';

const EVERY_MS = 10000;
const ORDER = { CLOSED: 8, ERROR: 0, SIGNAL: 1, LIVE: 2, WAIT: 3, NO_DATA: 4 };
const STATUS = { CLOSED: 'Market closed', SIGNAL: 'New signal', LIVE: 'Signal live', WAIT: 'Waiting', NO_DATA: 'No data', ERROR: 'Fault' };

const clock = (ms) => new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

/** Faults first (they must not hide), then signals, then whatever is closest to the bar. */
export function rankVerdicts(rows) {
  const gap = (v) => (v.scoreGap == null ? Infinity : v.scoreGap);
  return [...rows].sort((a, b) => (ORDER[a.status] ?? 9) - (ORDER[b.status] ?? 9) || gap(a) - gap(b));
}

/** Every market's latest engine verdict, plus scanner setups. Neither is presented as a signal unless it is one. */
export default function SignalsWatch({ fetcher, symbols, labelOf, enabled = true, onOpenChart }) {
  const [verdicts, setVerdicts] = useState(null);
  const [setups, setSetups] = useState([]);
  const [problem, setProblem] = useState(null);

  useEffect(() => {
    if (!enabled) return undefined;
    let dead = false;
    const load = async () => {
      const [v, s] = await Promise.allSettled([fetcher('/api/verdicts', 12000), fetcher('/api/scanner', 15000)]);
      if (dead) return;
      if (v.status === 'fulfilled' && v.value?.ok) {
        setVerdicts(v.value.verdicts || {});
        setProblem(null);
      } else {
        setProblem(v.value?.reason || 'The engine could not be reached. Anything shown below may be out of date.');
      }
      // A failed scan read clears the list: old setups must not look current.
      setSetups(s.status === 'fulfilled' ? s.value?.opportunities || [] : []);
    };
    load();
    const id = setInterval(() => { if (!document.hidden) load(); }, EVERY_MS);
    return () => { dead = true; clearInterval(id); };
  }, [fetcher, enabled]);

  if (!enabled) return null;
  const rows = rankVerdicts(symbols.map((s) => verdicts?.[s]).filter(Boolean));
  const recent = setups
    .filter((o) => symbols.includes(o.symbol))
    .sort((a, b) => (b.signaledAt ?? b.triggeredAt) - (a.signaledAt ?? a.triggeredAt))
    .slice(0, 8);

  return (
    <section className="sw" aria-label="Market watch">
      <h2 className="sw-title">Market watch</h2>
      {problem && <p className="sw-note sw-bad" role="alert">{problem}</p>}
      {!problem && rows.length === 0 && (
        <p className="sw-note">{verdicts ? 'The engine has not analysed these markets yet.' : 'Loading the engine’s latest read…'}</p>
      )}
      <ul className="sw-grid">
        {rows.map((v) => {
          const hasScore = v.score != null && v.scoreNeeded > 0;
          const near = v.status === 'WAIT' && hasScore && isClose(v.score, v.scoreNeeded);
          const lean = v.status === 'CLOSED' ? null : leanOf(v.lean);
          return (
            <li key={v.symbol}>
              <button type="button" className={`sw-card sw-${v.status}${near ? ' sw-near' : ''}`} onClick={() => onOpenChart?.(v.symbol)}>
                <span className="sw-head"><b>{labelOf(v.symbol)}</b><span>{near ? 'Getting close' : STATUS[v.status] || v.status}</span></span>
                <span className="sw-sub">
                  {lean && <b className={lean === 'BUY' ? 'sw-up' : lean === 'SELL' ? 'sw-down' : ''}>{LEAN_TEXT[lean]}</b>}
                  {hasScore && ` · score ${Math.round(v.score)} of ${Math.round(v.scoreNeeded)}`}
                </span>
                {hasScore && (
                  <span className="sw-bar" aria-hidden="true">
                    <i style={{ width: `${Math.min(100, (v.score / v.scoreNeeded) * 100)}%` }} />
                  </span>
                )}
                {v.missing?.length > 0 && <span className="sw-why">{v.missing.slice(0, 3).join('; ')}</span>}
                {v.at != null && <span className="sw-time">Checked {clock(v.at)}</span>}
              </button>
            </li>
          );
        })}
      </ul>

      {recent.length > 0 && (
        <>
          <h2 className="sw-title">Latest scanner setups</h2>
          <p className="sw-note">Chart patterns only. They have not passed the engine’s risk gates and are not approved signals.</p>
          <ul className="sw-list">
            {recent.map((o) => (
              <li key={o.id}>
                <button type="button" onClick={() => onOpenChart?.(o.symbol)}>
                  <span>{clock(o.signaledAt ?? o.triggeredAt)}</span>
                  <b className={o.direction === 'BUY' ? 'sw-up' : 'sw-down'}>{o.direction} {labelOf(o.symbol)} {o.timeframe}</b>
                  <span>{o.setupLabel}, grade {o.grade}{o.confirmed ? '' : ', still forming'}</span>
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
