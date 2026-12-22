import React, { useMemo, useState } from 'react';
import { usePoll } from '../lib/usePoll.js';
import './markets.css';

const SHORT = { XAUUSD: 'XAU', BTCUSDT: 'BTC', ETHUSDT: 'ETH', USOIL: 'OIL', EURUSD: 'EUR', GBPUSD: 'GBP', USDJPY: 'JPY', UUP: 'UUP' };
const sgn = (x, d = 2) => (x == null ? '—' : `${x > 0 ? '+' : ''}${x.toFixed(d)}%`);

/** What a correlation number means, in a sentence. Pure and unit-tested. */
export function describePair(a, b, r, name = (s) => s) {
  if (r == null) return `Not enough shared history yet to compare ${name(a)} and ${name(b)}.`;
  const m = Math.abs(r);
  const strength = m >= 0.7 ? 'strongly' : m >= 0.4 ? 'moderately' : m >= 0.2 ? 'weakly' : 'barely';
  if (m < 0.2) return `${name(a)} and ${name(b)} have barely moved in step lately (${r.toFixed(2)}), so they behave like separate bets.`;
  const way = r > 0 ? 'in the same direction' : 'in opposite directions';
  const tail = m >= 0.7 ? (r > 0 ? ' Two ideas on both are mostly one bet.' : ' A long on both would largely cancel out.') : '';
  return `${name(a)} and ${name(b)} have moved ${strength} ${way} (${r.toFixed(2)}).${tail}`;
}

const cellStyle = (r) => {
  if (r == null) return { background: 'rgba(255,255,255,0.03)' };
  const a = Math.min(1, Math.abs(r)) * 0.85;
  return { background: r >= 0 ? `rgba(25,211,162,${a})` : `rgba(255,77,106,${a})` };
};

function Heat({ data, name }) {
  const [sel, setSel] = useState(null);
  const syms = data.symbols;
  const pick = sel && { a: syms[sel[0]], b: syms[sel[1]], r: data.matrix[sel[0]][sel[1]] };
  if (syms.length < 2) return null;
  return (
    <section className="mk-card" aria-label="Which markets move together">
      <h3>Which markets move together</h3>
      <div className="mk-heat" style={{ '--n': syms.length }} role="grid" aria-label="Correlation matrix">
        <span />
        {syms.map((s) => <b key={s} className="mk-col" role="columnheader">{SHORT[s] || s}</b>)}
        {syms.map((a, i) => (
          <React.Fragment key={a}>
            <b className="mk-row" role="rowheader">{SHORT[a] || a}</b>
            {syms.map((b, j) => {
              const r = data.matrix[i][j];
              const on = sel && sel[0] === i && sel[1] === j;
              return (
                <button key={b} type="button" role="gridcell" disabled={i === j} className={`mk-cell${on ? ' on' : ''}${i === j ? ' self' : ''}`}
                  style={cellStyle(i === j ? null : r)} onClick={() => setSel([i, j])}
                  aria-label={`${name(a)} versus ${name(b)}: ${r == null ? 'no data' : r.toFixed(2)}`}>
                  {i === j ? '' : r == null ? '·' : r.toFixed(2).replace('0.', '.').replace('-0.', '-.')}
                </button>
              );
            })}
          </React.Fragment>
        ))}
      </div>
      <p className="mk-read" role="status">{pick ? describePair(pick.a, pick.b, pick.r, name) : 'Tap any square to read what it means. Green moves together, red moves opposite.'}</p>
    </section>
  );
}

function Mover({ m }) {
  const s = m.stretchAtr;
  const pos = s == null ? 50 : Math.max(0, Math.min(100, 50 + (s / 3) * 50));
  return (
    <li className="mk-mover">
      <div className="mk-mh"><b>{m.name}</b><span className={m.day > 0 ? 'up' : m.day < 0 ? 'down' : ''}>{sgn(m.day)}<small> today</small></span></div>
      <div className="mk-sub"><span>{sgn(m.week)} <small>5 days</small></span>{m.atrPct != null && <span>typical hour {m.atrPct}%</span>}</div>
      {s != null && (
        <>
          <div className="mk-meter" role="img" aria-label={`${m.stretchWords}, ${s.toFixed(1)} ranges from average`}><i className="mid" /><i className="dot" style={{ left: `${pos}%` }} /></div>
          <p className="mk-words">{m.stretchWords}{m.speedPercentile != null && <> · moving faster than {m.speedPercentile}% of recent hours</>}</p>
        </>
      )}
    </li>
  );
}

export default function MarketsTab({ fetcher, labelOf = (s) => s }) {
  const { data, error, loading, refresh } = usePoll(fetcher, '/api/market-map', { everyMs: 45_000 });
  const name = (s) => data?.names?.[s] || labelOf(s);
  const empty = data && (!data.symbols || data.symbols.length < 2) && !(data.movers || []).length;
  const movers = useMemo(() => data?.movers || [], [data]);

  if (loading && !data) return <div className="mk"><div className="mk-skel" role="status"><i /><i /><i /><span className="mk-sr">Loading market map</span></div></div>;
  if (error && !data) return <div className="mk"><div className="mk-empty" role="alert"><b>Could not load the market map</b><p>{error}</p><button type="button" onClick={refresh}>Try again</button></div></div>;
  if (empty) return <div className="mk"><div className="mk-empty"><b>Waiting for candle history</b><p>The map compares markets using their hourly history. It appears as soon as enough hours are loaded.</p></div></div>;

  return (
    <div className="mk">
      <header className="mk-top"><h2>Market map</h2><p>How the markets relate to each other right now.</p></header>
      {data.dollar && (
        <div className={`mk-dollar ${data.dollar.day > 0.15 ? 'up' : data.dollar.day < -0.15 ? 'down' : ''}`} role="status">
          <b>{sgn(data.dollar.day)}</b><span>{data.dollar.words} <small>(from {data.dollar.inputs} dollar pairs)</small></span>
        </div>
      )}
      <div className="mk-grid">
        <section className="mk-card" aria-label="Movers">
          <h3>Movers, strongest first</h3>
          <ul className="mk-movers">{movers.map((m) => <Mover key={m.symbol} m={m} />)}</ul>
        </section>
        <div className="mk-side">
          <Heat data={data} name={name} />
          {data.highlyRelated?.length > 0 && (
            <section className="mk-card" aria-label="Pairs that move together">
              <h3>Watch for double exposure</h3>
              <ul className="mk-pairs">{data.highlyRelated.map((p) => <li key={`${p.a}${p.b}`}><b className={p.r > 0 ? 'up' : 'down'}>{p.r > 0 ? '+' : ''}{p.r.toFixed(2)}</b><span>{p.meaning}</span></li>)}</ul>
            </section>
          )}
        </div>
      </div>
      {data.missing?.length > 0 && <p className="mk-foot">Not enough history yet for {data.missing.map(name).join(', ')}.</p>}
      <p className="mk-foot">Based on the {data.window}. {data.note}</p>
    </div>
  );
}
