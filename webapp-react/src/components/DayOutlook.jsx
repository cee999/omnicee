import React, { useEffect, useState } from 'react';
import './scanner.css';

const num = (v) => (Number.isFinite(v) ? v.toLocaleString('en-US', { maximumFractionDigits: v >= 100 ? 2 : 5 }) : '—');
const TF = { M15: '15 minutes', H1: '1 hour', H4: '4 hours', D1: '1 day' };
const TREND = { UP: 'rising', DOWN: 'falling', RANGE: 'moving sideways' };
const pc = (v) => (Number.isFinite(v) ? `${Math.round(v * 100)}%` : '—');

export default function DayOutlook({ fetcher, labelOf, fmtPrice }) {
  const [rows, setRows] = useState(null);
  const [symbol, setSymbol] = useState(null);
  useEffect(() => {
    let dead = false;
    let timer;
    // ask again quickly until the server has data (it may still be waking), then once a minute
    const go = () => fetcher('/api/day-outlook', 15000)
      .then((j) => { if (!dead) setRows(j.markets || []); return j.markets?.length; })
      .catch(() => 0)
      .then((n) => { if (!dead) timer = setTimeout(go, n ? 60000 : 5000); });
    go();
    return () => { dead = true; clearTimeout(timer); };
  }, [fetcher]);
  const m = rows?.find((r) => r.symbol === symbol) || rows?.[0];
  const price = (v) => (m && fmtPrice ? fmtPrice(m.symbol, v) : num(v));
  return (
    <section className="sc-record" aria-label="What to expect today" style={{ margin: 12, padding: 14 }}>
      <b>What to expect today</b>
      {!m ? <p className="sc-fine">Getting today’s prices. This can take up to a minute.</p> : (
        <>
          <div className="sc-chips" style={{ margin: '10px 0' }}>
            {rows.map((r) => <button key={r.symbol} type="button" className={r.symbol === m.symbol ? 'on' : ''} onClick={() => setSymbol(r.symbol)}>{labelOf(r.symbol)}</button>)}
          </div>
          <p><b className={m.bias === 'UP' ? 'sc-pos' : m.bias === 'DOWN' ? 'sc-neg' : ''}>{m.summary}</b></p>
          {m.record.calls > 0 && <p className="sc-fine">Checked on past days: right {Math.round(m.record.hitRate * 100)} times out of 100.</p>}
          {m.cautions.map((c) => <p key={c} className="sc-fine sc-neg">{c}</p>)}
          <p className="sc-fine">Price may stop rising near <b>{price(m.levels.r1)}</b> and stop falling near <b>{price(m.levels.s1)}</b>.</p>
          <p className="sc-fine">App signal right now: <b>{m.signal || 'none, so wait'}</b>.</p>
          <details>
            <summary className="sc-fine">More detail</summary>
            <p className="sc-fine">Yesterday’s lowest and highest: {price(m.levels.yesterdayLow)} and {price(m.levels.yesterdayHigh)}.</p>
            <p className="sc-fine">A normal day moves about {price(m.typicalDayRange)}.{m.rangeUsed != null ? ` Today has used ${pc(m.rangeUsed)} of that.` : ''}</p>
            <ul className="sc-recent">
              {m.sessions.filter((x) => x.days).map((x) => <li key={x.name}><b>{x.name} hours</b> ({x.utc} GMT): usually moves {price(x.typicalRange)}</li>)}
            </ul>
            <p className="sc-fine">{m.frames.map((f) => `${TF[f.tf] || f.tf}: ${TREND[f.trend] || 'unclear'}`).join(' · ')}</p>
            {m.news.map((n) => <p key={n.name + n.time} className="sc-fine">News at {new Date(n.time).toISOString().slice(11, 16)} GMT: {n.name}</p>)}
          </details>
        </>
      )}
    </section>
  );
}
