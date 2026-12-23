import React from 'react';
import { usePoll } from '../lib/usePoll.js';
import './signals-watch.css';

const r2 = (x) => (x == null ? 'no price' : `${x > 0 ? '+' : ''}${x.toFixed(2)}R`);
const RESULT = { win: 'Hit target', loss: 'Stopped', timeout: 'Timed out' };

/** What happened to the scanner's calls: the ones being followed now and the latest results. */
export default function ScannerResults({ fetcher, labelOf = (s) => s, onOpenChart }) {
  const { data, error } = usePoll(fetcher, '/api/scanner', { everyMs: 15_000 });
  const record = data?.record;
  if (!record) return error ? <p className="sw-note sw-bad" role="alert">Scanner results unavailable: {error}</p> : null;

  const row = (o, right, tone) => (
    <li key={o.id}>
      <button type="button" onClick={() => onOpenChart?.(o.symbol)}>
        <b className={o.direction === 'BUY' ? 'sw-up' : 'sw-down'}>{o.direction} {labelOf(o.symbol)} {o.timeframe}</b>
        <span>{o.setupLabel}</span>
        <span className={tone}>{right}</span>
      </button>
    </li>
  );

  return (
    <section className="sw" aria-label="Scanner results">
      <h2 className="sw-title">How the scanner’s calls turned out</h2>
      <p className="sw-note">
        Every closed-candle setup is followed to its stop, target or time limit. A setup type that keeps losing over at
        least 20 calls on a timeframe is marked down to the lowest grade until its results recover.
        R is the amount risked to the stop.
      </p>
      <p className="sw-note">
        {record.n} calls resolved, {record.open} being followed.
        {record.muted?.length ? ` Marked down for losing: ${record.muted.join(', ')}.` : ' No setup type is marked down now.'}
      </p>

      {data.watching?.length > 0 && (
        <>
          <h2 className="sw-title">Being monitored</h2>
          <ul className="sw-list">{data.watching.map((o) => row(o, `now ${r2(o.nowR)}`, o.nowR >= 0 ? 'sw-up' : 'sw-down'))}</ul>
        </>
      )}
      {record.recent?.length > 0 && (
        <>
          <h2 className="sw-title">Latest results</h2>
          <ul className="sw-list">{record.recent.map((o) => row(o, `${RESULT[o.outcome]} ${r2(o.r)}`, o.r >= 0 ? 'sw-up' : 'sw-down'))}</ul>
        </>
      )}
    </section>
  );
}
