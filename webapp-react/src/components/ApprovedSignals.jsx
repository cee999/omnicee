import React from 'react';
import './approved.css';

const isTrade = (s) => s.action === 'BUY' || s.action === 'SELL';
const when = (ms) => (ms ? new Date(ms).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : '');

function Card({ s, labelOf, fmtPrice, onOpenChart }) {
  const price = (v) => (v == null ? '—' : fmtPrice(s.symbol, v));
  return (
    <li className={`ap-card ap-${s.action.toLowerCase()}${s.open ? '' : ' ap-past'}`}>
      <div className="ap-head">
        <b className="ap-side">{s.action}</b>
        <b className="ap-market">{labelOf(s.symbol)}</b>
        <span className="ap-state">{s.open ? '● Active' : 'Earlier'}</span>
      </div>
      <dl className="ap-levels">
        <div><dt>Entry</dt><dd>{price(s.entry)}</dd></div>
        <div><dt>Stop loss</dt><dd>{price(s.stopLoss)}</dd></div>
        {(s.targets || []).slice(0, 3).map((t, i) => <div key={i}><dt>Take profit {i + 1}</dt><dd>{price(t)}</dd></div>)}
      </dl>
      <div className="ap-foot">
        <span>{when(s.timestamp)}{s.score != null ? ` · Score ${Math.round(s.score)}/100` : ''}</span>
        {onOpenChart && <button type="button" onClick={() => onOpenChart(s.symbol)}>View chart</button>}
      </div>
    </li>
  );
}

/** The app's headline: signals that passed every check. Open ones first, a few earlier ones after. */
export default function ApprovedSignals({ signals, labelOf, fmtPrice, onOpenChart, earlier = 0 }) {
  const trades = (signals || []).filter(isTrade).sort((a, b) => (b.timestamp || 0) - (a.timestamp || 0));
  const open = trades.filter((s) => s.open);
  const past = trades.filter((s) => !s.open).slice(0, earlier);
  const list = (rows) => (
    <ul className="ap-list">{rows.map((s) => <Card key={s.id} s={s} labelOf={labelOf} fmtPrice={fmtPrice} onOpenChart={onOpenChart} />)}</ul>
  );
  return (
    <section className="ap" aria-label="Approved signals">
      <h2 className="ap-title">Approved signals{open.length > 0 && <span className="ap-count">{open.length}</span>}</h2>
      {open.length ? list(open) : <p className="ap-none">No active signal right now. One appears here only after it passes every check.</p>}
      {past.length > 0 && (<><h3 className="ap-sub">Earlier signals</h3>{list(past)}</>)}
    </section>
  );
}
