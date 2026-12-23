import React, { useEffect, useState } from 'react';
import './scanner.css';

const num = (v) => (Number.isFinite(v) ? v.toLocaleString('en-US', { maximumFractionDigits: v >= 100 ? 2 : 5 }) : '—');
const pc = (v) => (Number.isFinite(v) ? `${Math.round(v * 100)}%` : '—');

export default function DayOutlook({ fetcher, labelOf, fmtPrice }) {
  const [rows, setRows] = useState(null);
  const [symbol, setSymbol] = useState(null);
  useEffect(() => {
    let dead = false;
    const go = () => fetcher('/api/day-outlook', 15000).then((j) => { if (!dead) setRows(j.markets || []); }).catch(() => {});
    go();
    const id = setInterval(go, 60000);
    return () => { dead = true; clearInterval(id); };
  }, [fetcher]);
  const m = rows?.find((r) => r.symbol === symbol) || rows?.[0];
  const price = (v) => (m && fmtPrice ? fmtPrice(m.symbol, v) : num(v));
  return (
    <section className="sc-record" aria-label="What to expect today" style={{ margin: 12, padding: 14 }}>
      <b>What to expect today</b>
      {!m ? <p className="sc-fine">{rows ? 'Not enough price history yet.' : 'Loading…'}</p> : (
        <>
          <div className="sc-chips" style={{ margin: '10px 0' }}>
            {rows.map((r) => <button key={r.symbol} type="button" className={r.symbol === m.symbol ? 'on' : ''} onClick={() => setSymbol(r.symbol)}>{labelOf(r.symbol)}</button>)}
          </div>
          <p><b className={m.bias === 'UP' ? 'sc-pos' : m.bias === 'DOWN' ? 'sc-neg' : ''}>{m.bias}</b> · {m.summary}</p>
          <p className="sc-fine">{m.record.calls ? `This lean was right ${pc(m.record.hitRate)} of ${m.record.calls} past days.` : 'Not enough history to test this lean.'} Main signal: {m.signal || 'none right now'}.</p>
          {m.cautions.map((c) => <p key={c} className="sc-fine sc-neg">{c}</p>)}
          <p className="sc-fine">Normal day range {price(m.typicalDayRange)}{m.rangeUsed != null ? `, ${pc(m.rangeUsed)} used so far` : ''}.</p>
          <p className="sc-fine">Levels: yesterday {price(m.levels.yesterdayLow)} – {price(m.levels.yesterdayHigh)} · pivot {price(m.levels.pivot)} · support {price(m.levels.s1)} · resistance {price(m.levels.r1)}</p>
          <ul className="sc-recent">
            {m.sessions.map((s) => <li key={s.name}><b>{s.name}</b> {s.utc} UTC ({s.status}): {s.days ? `usually moves ${price(s.typicalRange)}, closed up ${pc(s.closedUp)} of ${s.days} days` : 'no history yet'}</li>)}
          </ul>
          <p className="sc-fine">{m.frames.map((f) => `${f.tf} ${String(f.trend).toLowerCase()}, RSI ${f.rsi != null ? Math.round(f.rsi) : '—'}${f.squeeze ? ', squeezing' : ''}`).join(' · ')}</p>
          {m.news.map((n) => <p key={n.name + n.time} className="sc-fine">News {new Date(n.time).toISOString().slice(11, 16)} UTC: {n.name}</p>)}
        </>
      )}
    </section>
  );
}
