import React, { useCallback, useEffect, useMemo, useState } from 'react';
import ScanChart from './ScanChart.jsx';
import './scanner.css';

const TFS = ['M15', 'H1', 'H4', 'D1'];
const pct = (x) => (x == null ? '—' : `${Math.round(x * 100)}%`);
const dec = (v) => {
  if (v == null) return '—';
  const n = Number(v);
  const a = Math.abs(n);
  return n.toFixed(a >= 100 ? 2 : a >= 10 ? 3 : 5);
};
const agoS = (ms, now) => {
  const s = Math.max(0, Math.round((now - ms) / 1000));
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : `${Math.floor(s / 3600)}h ago`;
};
const VERDICT = {
  supportive: ['Supported by history', 'good'],
  mixed: ['Mixed history', 'warn'],
  insufficient: ['Too few past cases', 'dim'],
  unsupported: ['History does not support it', 'bad'],
};

/** Polls the scanner. Returns the latest snapshot and when it was last refreshed. */
export function useScanner(fetcher, enabled = true, everyMs = 6000) {
  const [snap, setSnap] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    if (!enabled) return undefined;
    let dead = false;
    const go = async () => {
      try {
        const j = await fetcher('/api/scanner', 15000);
        if (!dead) { setSnap(j); setErr(null); }
      } catch (e) { if (!dead && !e?.soft) setErr(String(e?.message || e)); }
    };
    go();
    const id = setInterval(go, everyMs);
    return () => { dead = true; clearInterval(id); };
  }, [fetcher, enabled, everyMs]);
  return { snap, err };
}

function Evidence({ o }) {
  const ev = o.evidence[o.evidence.basis];
  const [label, tone] = VERDICT[o.verdict] || VERDICT.insufficient;
  return (
    <div className="sc-evidence">
      <span className={`sc-pill sc-${tone}`}>{label}</span>
      <p>
        {ev.n > 0
          ? <>Across <b>{ev.n}</b> similar past {o.evidence.basis === 'pooled' ? 'setups on this timeframe (all markets)' : `setups on ${o.symbol} ${o.timeframe}`}, price hit the target first <b>{pct(ev.hitRate)}</b> of the time
            {' '}(95% range {pct(ev.ci95?.[0])}–{pct(ev.ci95?.[1])}) versus <b>{pct(ev.baselineHitRate)}</b> for a random entry. Average result <b>{ev.expectancyR > 0 ? '+' : ''}{ev.expectancyR}R</b>.</>
          : 'No comparable setups in the loaded history yet.'}
      </p>
    </div>
  );
}

function Card({ o, active, onPick, now }) {
  const [open, setOpen] = useState(false);
  const buy = o.direction === 'BUY';
  return (
    <article className={`sc-card ${buy ? 'sc-buy' : 'sc-sell'}${active ? ' is-active' : ''}`}>
      <button type="button" className="sc-cardhead" onClick={() => onPick(o)} aria-pressed={active}>
        <span className={`sc-grade sc-g${o.grade}`} title={`Quality ${o.quality}/100`}>{o.grade}</span>
        <span className="sc-headtext">
          <strong>{buy ? 'BUY' : 'SELL'} {o.symbol} <em>{o.timeframe}</em></strong>
          <small>{o.setupLabel} · {o.confirmed ? 'candle closed' : 'forming'} · {agoS(o.triggeredAt, now)}</small>
        </span>
        <span className="sc-q"><b>{o.quality}</b><small>/100</small></span>
      </button>
      <div className="sc-levels">
        <div><small>Entry</small><b>{dec(o.entry)}</b></div>
        <div><small>Stop</small><b className="sc-neg">{dec(o.stop)}</b></div>
        <div><small>Target 1</small><b className="sc-pos">{dec(o.target1)}</b></div>
        <div><small>Target 2</small><b className="sc-pos">{dec(o.target2)}</b></div>
      </div>
      <Evidence o={o} />
      <ul className="sc-reasons">{o.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
      <button type="button" className="sc-more" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        {open ? 'Hide' : 'Show'} how the score is built
      </button>
      {open && (
        <div className="sc-breakdown">
          {o.scoreBreakdown.map((p) => (
            <div key={p.label}><span>{p.label}</span><b className={p.points >= 0 ? 'sc-pos' : 'sc-neg'}>{p.points >= 0 ? '+' : ''}{p.points}</b></div>
          ))}
          <p className="sc-fine">Statistics use exactly this trade: {o.evidence.tradeDefinition}. Past results do not guarantee future ones.</p>
        </div>
      )}
    </article>
  );
}

function ReadsTable({ snap, symbols, tf, onPick }) {
  return (
    <div className="sc-reads" role="table" aria-label="Chart reads">
      <div className="sc-readrow sc-readhead" role="row">
        <span>Market</span><span>Trend</span><span>RSI</span><span>Last candle</span><span>Next 12 bars</span>
      </div>
      {symbols.map((s) => {
        const r = snap?.reads?.[s]?.[tf];
        if (!r) return null;
        return (
          <button key={s} type="button" className="sc-readrow" role="row" onClick={() => onPick(s)}>
            <b>{s}</b>
            <span className={`sc-trend sc-t${r.trend}`}>{r.trend === 'UP' ? '▲ Up' : r.trend === 'DOWN' ? '▼ Down' : '◆ Range'}{r.squeeze ? ' · squeeze' : ''}</span>
            <span>{r.rsi ?? '—'}</span>
            <span className="sc-dimtxt">{r.lastCandle}</span>
            <span>{r.probUp == null ? '—' : <span className={r.probUp >= 0.5 ? 'sc-pos' : 'sc-neg'}>{pct(r.probUp)} up</span>}</span>
          </button>
        );
      })}
    </div>
  );
}

export default function ScannerTab({ fetcher, symbols, theme, initialSymbol, now }) {
  const { snap, err } = useScanner(fetcher);
  const [symbol, setSymbol] = useState(initialSymbol || symbols[0]);
  const [tf, setTf] = useState('H1');
  const [minGrade, setMinGrade] = useState('C');
  const [sel, setSel] = useState(null);
  const [detail, setDetail] = useState(null);

  useEffect(() => {
    let dead = false;
    const go = async () => {
      try {
        const j = await fetcher(`/api/scanner/${symbol}?timeframe=${tf}`, 12000);
        if (!dead) setDetail(j);
      } catch (_) { if (!dead) setDetail(null); }
    };
    go();
    const id = setInterval(go, 6000);
    return () => { dead = true; clearInterval(id); };
  }, [fetcher, symbol, tf]);

  const order = { A: 4, B: 3, C: 2, D: 1 };
  const opps = useMemo(
    () => (snap?.opportunities || []).filter((o) => order[o.grade] >= order[minGrade]),
    [snap, minGrade], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const pick = useCallback((o) => { setSymbol(o.symbol); setTf(o.timeframe); setSel(o); }, []);
  const counts = useMemo(() => {
    const c = { A: 0, B: 0, C: 0, D: 0 };
    (snap?.opportunities || []).forEach((o) => { c[o.grade] += 1; });
    return c;
  }, [snap]);
  const t = now || Date.now();
  const stale = snap && t - snap.updatedAt > 60000;
  const read = detail?.read;

  return (
    <div className="sc">
      <header className="sc-head">
        <div>
          <h1><span className={`sc-live${stale ? ' is-stale' : ''}`} aria-hidden="true" />Live chart scanner</h1>
          <p>
            {snap
              ? <>Reading <b>{snap.seriesScanned}</b> charts across {symbols.length} markets{stale ? ' — data is stale, reconnecting' : `, refreshed ${agoS(snap.updatedAt, t)}`}. Every setup below is measured against how price reacted the last times the same thing happened.</>
              : 'Loading the first scan…'}
          </p>
        </div>
        <div className="sc-counts" aria-label="Opportunities by grade">
          {['A', 'B', 'C'].map((g) => <span key={g} className={`sc-grade sc-g${g}`}>{g}<b>{counts[g]}</b></span>)}
        </div>
      </header>
      {err && <div className="sc-banner" role="alert">Scanner unavailable: {err}</div>}
      {snap && snap.enabled === false && <div className="sc-banner">The scanner is switched off on the server.</div>}

      <div className="sc-grid">
        <section className="sc-chartcol">
          <div className="sc-bar">
            <div className="sc-seg" role="tablist" aria-label="Market">
              {symbols.map((s) => (
                <button key={s} type="button" role="tab" aria-selected={s === symbol} className={s === symbol ? 'on' : ''} onClick={() => { setSymbol(s); setSel(null); }}>{s}</button>
              ))}
            </div>
            <div className="sc-seg" role="tablist" aria-label="Timeframe">
              {TFS.map((x) => (
                <button key={x} type="button" role="tab" aria-selected={x === tf} className={x === tf ? 'on' : ''} onClick={() => { setTf(x); setSel(null); }}>{x}</button>
              ))}
            </div>
          </div>
          <ScanChart symbol={symbol} timeframe={tf} fetcher={fetcher} detail={detail} opps={snap?.opportunities} selected={sel} theme={theme} />
          {read && (
            <div className="sc-readout">
              <div><small>Trend</small><b className={`sc-t${read.trend}`}>{read.trend}</b></div>
              <div><small>RSI</small><b>{read.rsi ?? '—'}</b></div>
              <div><small>Volatility</small><b>{read.squeeze ? 'Squeeze' : `${read.atrPct}% ATR`}</b></div>
              <div><small>Last candle</small><b className="sc-small">{read.lastCandle}</b></div>
              <div><small>At levels, price…</small><b className="sc-small">{read.levelReaction?.n ? `bounced ${pct(read.levelReaction.bouncePct)} · broke ${pct(read.levelReaction.breakPct)} (n=${read.levelReaction.n})` : 'not enough history'}</b></div>
              <div><small>Next 12 bars</small><b className="sc-small">{read.forecast ? `${pct(read.forecast.probUp)} up · likely ${dec(read.forecast.p25)}–${dec(read.forecast.p75)}` : '—'}</b></div>
            </div>
          )}
          <p className="sc-fine">Lines on the chart: green S = support, red R = resistance (number = times it held), blue dotted = middle-50% range price has covered over 12 bars in similar trends. This is a statistical range, not a promise.</p>
          <ReadsTable snap={snap} symbols={symbols} tf={tf} onPick={(s) => { setSymbol(s); setSel(null); }} />
        </section>

        <section className="sc-listcol">
          <div className="sc-bar">
            <span className="sc-label">Show grade</span>
            <div className="sc-seg">
              {['A', 'B', 'C', 'D'].map((g) => <button key={g} type="button" className={g === minGrade ? 'on' : ''} onClick={() => setMinGrade(g)}>{g}+</button>)}
            </div>
          </div>
          {opps.length === 0 && snap && <div className="sc-empty">No setups at this grade right now. The scanner re-reads every chart every few seconds and will light up the moment one forms.</div>}
          <div className="sc-list">
            {opps.map((o) => <Card key={o.id} o={o} active={sel?.id === o.id} onPick={pick} now={t} />)}
          </div>
        </section>
      </div>
    </div>
  );
}

/** One-line live summary for the Home screen. */
export function ScannerStrip({ fetcher, onOpen }) {
  const { snap } = useScanner(fetcher, true, 10000);
  const top = snap?.opportunities?.[0];
  if (!snap || snap.enabled === false) return null;
  const n = snap.opportunities.length;
  return (
    <button type="button" className="sc-strip" onClick={onOpen}>
      <span className="sc-live" aria-hidden="true" />
      <b>{n} live setup{n === 1 ? '' : 's'}</b>
      {top && <span>Best: {top.direction} {top.symbol} {top.timeframe} · {top.setupLabel} · grade {top.grade}</span>}
      <em>Open scanner →</em>
    </button>
  );
}
