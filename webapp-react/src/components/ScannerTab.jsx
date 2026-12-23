import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import lazyScreen from '../lib/lazyScreen.js';
import { newsRisk } from '../lib/newsWire.js';
import TradingViewFrame from './terminal/TradingViewFrame.jsx';
import './scanner.css';

const ScanChart = lazyScreen(() => import('./ScanChart.jsx'));
const TFS = ['M15', 'H1', 'H4', 'D1'];
const GRADE_RANK = { A: 4, B: 3, C: 2, D: 1 };
const pct = (x) => (x == null ? '—' : `${Math.round(x * 100)}%`);
const dec = (v) => {
  if (v == null) return '—';
  const n = Number(v);
  const a = Math.abs(n);
  return n.toFixed(a >= 1000 ? 2 : a >= 20 ? 3 : 5);
};
const agoS = (ms, now) => {
  const s = Math.max(0, Math.round((now - ms) / 1000));
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : `${Math.floor(s / 3600)}h ago`;
};
const VERDICT = {
  supportive: ['Backed by history', 'good'],
  mixed: ['Mixed history', 'warn'],
  insufficient: ['Too few past cases', 'dim'],
  unsupported: ['History does not back it', 'bad'],
};
const firedAt = (o) => o.signaledAt ?? o.triggeredAt;
const clock = (ms) => new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
const left = (ms) => (ms < 3600000 ? `${Math.max(1, Math.ceil(ms / 60000))}m` : `${Math.round(ms / 3600000)}h`);
const AGE_GROUPS = [
  ['Last 15 minutes', 15 * 60000],
  ['15 to 60 minutes ago', 60 * 60000],
  ['1 to 4 hours ago', 4 * 3600000],
  ['Older than 4 hours', Infinity],
];

/** Newest first, split into age bands. Empty bands are dropped. */
export function groupByAge(opps, now) {
  const sorted = [...opps].sort((a, b) => firedAt(b) - firedAt(a) || b.quality - a.quality);
  let floor = -Infinity;
  return AGE_GROUPS.map(([label, ceil]) => {
    const items = sorted.filter((o) => { const age = now - firedAt(o); return age >= floor && age < ceil; });
    floor = ceil;
    return { label, items };
  }).filter((g) => g.items.length);
}

const BIAS_TONE = { 'STRONG BUY': 'up', BUY: 'up', NEUTRAL: 'flat', SELL: 'down', 'STRONG SELL': 'down' };

/* ------------------------------------------------------------------ hooks */
function useMediaQuery(query) {
  const read = () => (typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(query).matches : false);
  const [match, setMatch] = useState(read);
  useEffect(() => {
    if (!window.matchMedia) return undefined;
    const mq = window.matchMedia(query);
    const on = () => setMatch(mq.matches);
    on();
    mq.addEventListener?.('change', on);
    return () => mq.removeEventListener?.('change', on);
  }, [query]);
  return match;
}

function useChartHeight(wide) {
  const calc = () => (wide ? 540 : Math.round(Math.min(Math.max((window.innerHeight || 700) * 0.5, 300), 460)));
  const [h, setH] = useState(calc);
  useEffect(() => {
    const on = () => setH(calc());
    on();
    window.addEventListener('resize', on);
    window.addEventListener('orientationchange', on);
    return () => { window.removeEventListener('resize', on); window.removeEventListener('orientationchange', on); };
  }, [wide]); // eslint-disable-line react-hooks/exhaustive-deps
  return h;
}

/** Polls the scanner. Returns the latest snapshot and any error. */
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
    const id = setInterval(() => { if (!document.hidden) go(); }, everyMs);
    const shown = () => { if (!document.hidden) go(); };
    document.addEventListener('visibilitychange', shown);
    return () => { dead = true; clearInterval(id); document.removeEventListener('visibilitychange', shown); };
  }, [fetcher, enabled, everyMs]);
  return { snap, err };
}

/** Announces grade A/B setups the moment they appear (first snapshot is the baseline, so no flood). */
function useNewSetupAlert(snap) {
  const seen = useRef(null);
  const [toast, setToast] = useState(null);
  useEffect(() => {
    if (!snap?.opportunities) return;
    const ids = new Set(snap.opportunities.map((o) => o.id));
    if (seen.current) {
      const fresh = snap.opportunities.find((o) => !seen.current.has(o.id) && o.confirmed && GRADE_RANK[o.grade] >= 3);
      if (fresh) {
        setToast(fresh);
        try { navigator.vibrate?.([70, 40, 70]); } catch (_) { /* not supported */ }
      }
    }
    seen.current = ids;
  }, [snap]);
  useEffect(() => {
    if (!toast) return undefined;
    const id = setTimeout(() => setToast(null), 9000);
    return () => clearTimeout(id);
  }, [toast]);
  return [toast, () => setToast(null)];
}

/* -------------------------------------------------------------- small parts */
function Meter({ score }) {
  const half = Math.min(50, Math.abs(score) / 2);
  return (
    <span className="sc-meter" role="img" aria-label={`Bias score ${score} out of 100 ${score >= 0 ? 'bullish' : 'bearish'}`}>
      <i className={score >= 0 ? 'up' : 'down'} style={{ left: score >= 0 ? '50%' : `${50 - half}%`, width: `${half}%` }} />
    </span>
  );
}

function BiasStrip({ confluence, symbols, labelOf, symbol, onPick }) {
  const rows = symbols.map((s) => confluence?.[s]).filter(Boolean).sort((a, b) => Math.abs(b.score) - Math.abs(a.score));
  if (!rows.length) return null;
  return (
    <div className="sc-bias" role="list" aria-label="Market bias, strongest first">
      {rows.map((c) => (
        <button key={c.symbol} type="button" role="listitem" onClick={() => onPick(c.symbol)}
          className={`sc-biaschip sc-bc-${BIAS_TONE[c.label]}${c.symbol === symbol ? ' on' : ''}`}>
          <b>{labelOf(c.symbol)}</b>
          <span>{c.label}</span>
          <Meter score={c.score} />
          <small>{c.agreement}</small>
        </button>
      ))}
    </div>
  );
}

function Evidence({ o }) {
  const ev = o.evidence[o.evidence.basis];
  const [label, tone] = VERDICT[o.verdict] || VERDICT.insufficient;
  return (
    <div className="sc-evidence">
      <span className={`sc-pill sc-${tone}`}>{label}</span>
      <p>
        {ev.n > 0
          ? <>In <b>{ev.n}</b> similar past cases {o.evidence.basis === 'pooled' ? 'on this timeframe (all markets)' : `on ${o.symbol} ${o.timeframe}`}, price reached the target first <b>{pct(ev.hitRate)}</b> of the time
            {' '}(likely {pct(ev.ci95?.[0])}–{pct(ev.ci95?.[1])}), against <b>{pct(ev.baselineHitRate)}</b> for a random entry. Average result <b>{ev.expectancyR > 0 ? '+' : ''}{ev.expectancyR}R</b>.</>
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
          <small>{o.setupLabel} · {o.confirmed ? 'candle closed' : 'forming'}</small>
          <small>{clock(firedAt(o))} · {agoS(firedAt(o), now)}{o.expiresAt ? ` · clears in ${left(o.expiresAt - now)}` : ''}</small>
        </span>
        <span className="sc-q"><b>{o.quality}</b><small>/100</small></span>
      </button>
      {o.price != null && <p className="sc-fine sc-now">Price now <b>{dec(o.price)}</b>. Entry is the signal candle’s price, so check the gap and your broker’s quote.</p>}
      <div className="sc-levels">
        <div><small>Entry</small><b>{dec(o.entry)}</b></div>
        <div><small>Stop</small><b className="sc-neg">{dec(o.stop)}</b></div>
        <div><small>Target 1</small><b className="sc-pos">{dec(o.target1)}</b></div>
        <div><small>Target 2</small><b className="sc-pos">{dec(o.target2)}</b></div>
      </div>
      {o.signal && <p className="sc-fine"><span className={`sc-pill sc-${o.signal === 'agrees' ? 'good' : o.signal === 'conflicts' ? 'bad' : 'dim'}`}>{o.signal === 'none' ? 'No main signal yet' : `${o.signal === 'agrees' ? 'Agrees' : 'Conflicts'} with main signal`}</span></p>}
      {o.warnings?.map((w) => <p key={w} className="sc-fine sc-neg">{w}</p>)}
      <Evidence o={o} />
      <button type="button" className="sc-more" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        {open ? 'Hide details' : 'Why this setup, and how it scores'}
      </button>
      {open && (
        <div className="sc-details">
          <ul className="sc-reasons">{o.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
          <div className="sc-breakdown">
            {o.scoreBreakdown.map((p) => (
              <div key={p.label}><span>{p.label}</span><b className={p.points >= 0 ? 'sc-pos' : 'sc-neg'}>{p.points >= 0 ? '+' : ''}{p.points}</b></div>
            ))}
          </div>
          <p className="sc-fine">Statistics describe exactly this trade: {o.evidence.tradeDefinition}. Past results do not guarantee future ones.</p>
        </div>
      )}
    </article>
  );
}

function RecordPanel({ record }) {
  const [open, setOpen] = useState(false);
  if (!record) return null;
  return (
    <section className="sc-record" aria-label="Live track record">
      <button type="button" className="sc-recordhead" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <span><b>Live track record</b><small>How the scanner's own calls actually turned out</small></span>
        <span className="sc-recordnum">
          {record.n ? <><b>{pct(record.hitRate)}</b><small>{record.n} resolved</small></> : <small>{record.open} being tracked</small>}
        </span>
      </button>
      {open && (
        <div className="sc-recordbody">
          {record.n === 0
            ? <p className="sc-fine">Every confirmed call is tracked from its signal candle with the same stop and target shown on its card. Results appear here as calls hit their stop, their target, or time out.</p>
            : (
              <>
                <div className="sc-recordgrid">
                  <div><small>Hit target</small><b className="sc-pos">{record.wins}</b></div>
                  <div><small>Stopped</small><b className="sc-neg">{record.losses}</b></div>
                  <div><small>Timed out</small><b>{record.timeouts}</b></div>
                  <div><small>Avg result</small><b className={record.expectancyR >= 0 ? 'sc-pos' : 'sc-neg'}>{record.expectancyR > 0 ? '+' : ''}{record.expectancyR}R</b></div>
                </div>
                <p className="sc-fine">Hit rate {pct(record.hitRate)} with a likely range of {pct(record.ci95[0])}–{pct(record.ci95[1])} — the range narrows as more calls resolve.</p>
                <div className="sc-grades">
                  {['A', 'B', 'C', 'D'].filter((g) => record.byGrade[g].n).map((g) => (
                    <span key={g} className={`sc-grade sc-g${g}`}>{g}<b>{pct(record.byGrade[g].hitRate)} · {record.byGrade[g].n}</b></span>
                  ))}
                </div>
                <ul className="sc-recent">
                  {Object.entries(record.bySetup || {}).map(([k, v]) => <li key={k}>{k}: <b>{pct(v.hitRate)}</b> hit, {v.expectancyR}R average, {v.n} calls</li>)}
                </ul>
                {record.muted?.length > 0 && <p className="sc-fine sc-neg">Muted for losing: {record.muted.join(', ')}</p>}
                <ul className="sc-recent">
                  {record.recent.slice(0, 6).map((r) => (
                    <li key={r.id}><span className={`sc-pill sc-${r.outcome === 'win' ? 'good' : r.outcome === 'loss' ? 'bad' : 'dim'}`}>{r.outcome === 'win' ? 'Target' : r.outcome === 'loss' ? 'Stopped' : 'Timed out'}</span>
                      {r.direction} {r.symbol} {r.timeframe} · {r.setupLabel} <b className={r.r >= 0 ? 'sc-pos' : 'sc-neg'}>{r.r > 0 ? '+' : ''}{r.r}R</b></li>
                  ))}
                </ul>
              </>
            )}
        </div>
      )}
    </section>
  );
}

/** Plain reading of one market, built only from the scanner's own numbers. */
export function marketStory(reads = {}) {
  const have = TFS.filter((tf) => reads[tf]);
  if (!have.length) return ['Not enough price history to read this market yet.'];
  const of = (trend) => have.filter((tf) => reads[tf].trend === trend);
  const up = of('UP'); const down = of('DOWN');
  const out = [];
  if (up.length && down.length) out.push(`Timeframes disagree: up on ${up.join(', ')}, down on ${down.join(', ')}.`);
  else if (up.length) out.push(`Trending up on ${up.join(', ')}, with no timeframe trending down.`);
  else if (down.length) out.push(`Trending down on ${down.join(', ')}, with no timeframe trending up.`);
  else out.push('No timeframe is trending; price is ranging.');
  const main = reads.H1 ? 'H1' : have[0];
  const r = reads[main];
  if (r.rsi >= 70) out.push(`${main} RSI ${r.rsi} is stretched upward, so buying here is chasing.`);
  else if (r.rsi != null && r.rsi <= 30) out.push(`${main} RSI ${r.rsi} is stretched downward, so selling here is chasing.`);
  if (r.squeeze) out.push(`${main} volatility is compressed; a larger move often follows, direction unknown.`);
  const near = (lv, name) => { if (lv?.distAtr != null && lv.distAtr <= 1) out.push(`Price is close to ${name} at ${dec(lv.price)} (${lv.touches} touches, ${main}).`); };
  near(r.nearestSupport, 'support');
  near(r.nearestResistance, 'resistance');
  return out;
}

function MarketDetail({ reads }) {
  return (
    <div className="sc-mktdetail">
      <ul className="sc-reasons">{marketStory(reads).map((s) => <li key={s}>{s}</li>)}</ul>
      {TFS.filter((tf) => reads[tf]).map((tf) => {
        const r = reads[tf];
        return (
          <dl key={tf}>
            <dt>{tf} <span className={`sc-t${r.trend}`}>{r.trend}</span></dt>
            <dd>RSI {r.rsi ?? '—'} · {r.squeeze ? 'squeeze' : `${r.atrPct}% ATR`} · {r.lastCandle}</dd>
            <dd>Support {dec(r.nearestSupport?.price)} · Resistance {dec(r.nearestResistance?.price)}</dd>
            {r.probUp != null && <dd>{pct(r.probUp)} of similar past cases closed higher 12 bars later</dd>}
          </dl>
        );
      })}
    </div>
  );
}

function MarketCard({ symbol, label, snap, onPick, risk }) {
  const [open, setOpen] = useState(false);
  const c = snap?.confluence?.[symbol];
  const reads = snap?.reads?.[symbol] || {};
  return (
    <div className="sc-mktwrap">
    <button type="button" className="sc-mkt" onClick={() => onPick(symbol)}>
      <span className="sc-mkthead"><b>{label}</b>{c && <span className={`sc-pill sc-bc-${BIAS_TONE[c.label]}`}>{c.label} {c.score > 0 ? '+' : ''}{c.score}</span>}</span>
      <span className="sc-tfdots" aria-label="Trend by timeframe">
        {TFS.map((tf) => {
          const r = reads[tf];
          return <span key={tf} className={`sc-tf sc-t${r?.trend || 'NA'}`}><small>{tf}</small>{r ? (r.trend === 'UP' ? '▲' : r.trend === 'DOWN' ? '▼' : '◆') : '·'}</span>;
        })}
      </span>
      {risk && risk.total > 0 && (
        <span className={`sc-news${risk.high > 0 ? ' hi' : ''}`} title={risk.latest?.headline}>
          {risk.high > 0 ? `⚡ ${risk.high} high-impact headline${risk.high > 1 ? 's' : ''}` : `${risk.total} headline${risk.total > 1 ? 's' : ''}`} · 3h
        </span>
      )}
      <span className="sc-mktfoot">
        <span>RSI {reads.H1?.rsi ?? '—'}</span>
        <span>{reads.H1?.lastCandle || '—'}</span>
        <span>{reads.H1?.probUp == null ? '—' : <span className={reads.H1.probUp >= 0.5 ? 'sc-pos' : 'sc-neg'}>{pct(reads.H1.probUp)} up next 12h</span>}</span>
      </span>
    </button>
    <button type="button" className="sc-more" aria-expanded={open} onClick={() => setOpen((v) => !v)}>{open ? 'Hide detail' : `${label} in detail`}</button>
    {open && <MarketDetail reads={reads} />}
    </div>
  );
}

function Toast({ o, onOpen, onClose }) {
  if (!o) return null;
  return (
    <div className="sc-toast" role="status" aria-live="polite">
      <button type="button" onClick={() => { onOpen(o); onClose(); }}>
        <span className={`sc-grade sc-g${o.grade}`}>{o.grade}</span>
        <span><b>New {o.grade}-grade {o.direction.toLowerCase()}: {o.symbol} {o.timeframe}</b><small>{o.setupLabel} — tap to view</small></span>
      </button>
      <button type="button" className="sc-x" onClick={onClose} aria-label="Dismiss">×</button>
    </div>
  );
}

/* --------------------------------------------------------------------- tab */
export default function ScannerTab({ fetcher, symbols, theme, symbol: symbolProp, onSymbolChange, labelOf = (s) => s, now, news = [] }) {
  const wide = useMediaQuery('(min-width: 1100px)');
  const chartHeight = useChartHeight(wide);
  const { snap, err } = useScanner(fetcher);
  const [symbolLocal, setSymbolLocal] = useState(symbols[0]);
  const symbol = symbolProp || symbolLocal;
  const setSymbol = useCallback((s) => { setSymbolLocal(s); onSymbolChange?.(s); }, [onSymbolChange]);
  const [tf, setTf] = useState('H1');
  const [view, setView] = useState('setups');          // phone / tablet: setups | chart | markets
  const [engine, setEngine] = useState('omni');        // omni | tv
  const [minGrade, setMinGrade] = useState('C');
  const [side, setSide] = useState('ALL');
  const [order, setOrder] = useState('time');          // time | quality
  const [sel, setSel] = useState(null);
  const [detail, setDetail] = useState(null);
  const [toast, closeToast] = useNewSetupAlert(snap);

  useEffect(() => {
    let dead = false;
    const go = async () => {
      try {
        const j = await fetcher(`/api/scanner/${symbol}?timeframe=${tf}`, 12000);
        if (!dead) setDetail(j);
      } catch (_) { if (!dead) setDetail(null); }
    };
    setDetail(null);
    go();
    const id = setInterval(() => { if (!document.hidden) go(); }, 6000);
    return () => { dead = true; clearInterval(id); };
  }, [fetcher, symbol, tf]);

  const opps = useMemo(
    () => (snap?.opportunities || []).filter((o) => GRADE_RANK[o.grade] >= GRADE_RANK[minGrade] && (side === 'ALL' || o.direction === side)),
    [snap, minGrade, side],
  );
  const counts = useMemo(() => {
    const c = { A: 0, B: 0, C: 0, D: 0 };
    (snap?.opportunities || []).forEach((o) => { c[o.grade] += 1; });
    return c;
  }, [snap]);
  const t = now || Date.now();
  const groups = order === 'time' ? groupByAge(opps, t) : [{ label: null, items: opps }];
  const symbolOpps = useMemo(() => (snap?.opportunities || []).filter((o) => o.symbol === symbol), [snap, symbol]);

  const pick = useCallback((o) => { setSymbol(o.symbol); setTf(o.timeframe); setSel(o); setEngine('omni'); if (!wide) setView('chart'); }, [setSymbol, wide]);
  const pickMarket = useCallback((s) => { setSymbol(s); setSel(null); if (!wide) setView('chart'); }, [setSymbol, wide]);

  const stale = snap && t - snap.updatedAt > 60000;
  const read = detail?.read;
  const bias = snap?.confluence?.[symbol];

  const header = (
    <header className="sc-head">
      <div>
        <h1><span className={`sc-live${stale ? ' is-stale' : ''}`} aria-hidden="true" />Live scanner</h1>
        <p>
          {snap
            ? <>Reading <b>{snap.seriesScanned}</b> charts{stale ? ' — data is stale, reconnecting' : `, updated ${agoS(snap.updatedAt, t)}`}.</>
            : 'Loading the first scan…'}
        </p>
      </div>
      <div className="sc-counts" aria-label="Setups by grade">
        {['A', 'B', 'C'].map((g) => <span key={g} className={`sc-grade sc-g${g}`}>{g}<b>{counts[g]}</b></span>)}
      </div>
    </header>
  );

  const setupsPanel = (
    <section className="sc-panel" aria-label="Live setups">
      <div className="sc-bar">
        <div className="sc-seg" role="group" aria-label="Minimum grade">
          {['A', 'B', 'C', 'D'].map((g) => <button key={g} type="button" aria-pressed={g === minGrade} className={g === minGrade ? 'on' : ''} onClick={() => setMinGrade(g)}>{g === 'D' ? 'All' : `${g}+`}</button>)}
        </div>
        <div className="sc-seg" role="group" aria-label="Direction">
          {[['ALL', 'Both'], ['BUY', 'Buy'], ['SELL', 'Sell']].map(([k, l]) => <button key={k} type="button" aria-pressed={k === side} className={k === side ? 'on' : ''} onClick={() => setSide(k)}>{l}</button>)}
        </div>
      </div>
      <div className="sc-bar">
        <div className="sc-seg" role="group" aria-label="Sort setups">
          {[['time', 'Newest'], ['quality', 'Best quality']].map(([k, l]) => <button key={k} type="button" aria-pressed={k === order} className={k === order ? 'on' : ''} onClick={() => setOrder(k)}>{l}</button>)}
        </div>
      </div>
      {opps.length === 0 && snap && <div className="sc-empty">No setups match this filter right now. The scanner re-reads every chart every few seconds and will alert you the moment one forms.</div>}
      {groups.map((g) => (
        <div key={g.label || 'all'} className="sc-group">
          {g.label && <h2 className="sc-grouphead">{g.label} <small>{g.items.length}</small></h2>}
          <div className="sc-list">{g.items.map((o) => <Card key={o.id} o={o} active={sel?.id === o.id} onPick={pick} now={t} />)}</div>
        </div>
      ))}
      {snap?.late > 0 && <p className="sc-fine">{snap.late} setup{snap.late > 1 ? 's' : ''} not shown because price has already moved too far from the entry.</p>}
      {snap?.expired > 0 && <p className="sc-fine">{snap.expired} older setup{snap.expired > 1 ? 's' : ''} cleared from this list. Confirmed ones are still tracked in the record below.</p>}
      <BiasStrip confluence={snap?.confluence} symbols={symbols} labelOf={labelOf} symbol={symbol} onPick={pickMarket} />
      <RecordPanel record={snap?.record} />
    </section>
  );

  const chartPanel = (
    <section className="sc-panel" aria-label="Chart">
      {!wide && sel && (
        <div className="sc-selbar">
          <button type="button" onClick={() => setView('setups')}>← Setups</button>
          <span className={sel.direction === 'BUY' ? 'sc-pos' : 'sc-neg'}><b>{sel.direction} {sel.symbol} {sel.timeframe}</b></span>
          <span>E {dec(sel.entry)} · S {dec(sel.stop)} · T {dec(sel.target1)}</span>
          <button type="button" onClick={() => setSel(null)} aria-label="Clear selected setup">×</button>
        </div>
      )}
      <div className="sc-chips" role="tablist" aria-label="Market">
        {symbols.map((s) => (
          <button key={s} type="button" role="tab" aria-selected={s === symbol} className={s === symbol ? 'on' : ''} onClick={() => { setSymbol(s); setSel(null); }}>{labelOf(s)}</button>
        ))}
      </div>
      <div className="sc-bar">
        <div className="sc-seg sc-grow" role="tablist" aria-label="Timeframe">
          {TFS.map((x) => <button key={x} type="button" role="tab" aria-selected={x === tf} className={x === tf ? 'on' : ''} onClick={() => { setTf(x); setSel(null); }}>{x}</button>)}
        </div>
        <div className="sc-seg" role="group" aria-label="Chart engine">
          <button type="button" aria-pressed={engine === 'omni'} className={engine === 'omni' ? 'on' : ''} onClick={() => setEngine('omni')}>Scanner</button>
          <button type="button" aria-pressed={engine === 'tv'} className={engine === 'tv' ? 'on' : ''} onClick={() => setEngine('tv')}>TradingView</button>
        </div>
      </div>
      {engine === 'omni'
        ? (
          <React.Suspense fallback={<div style={{ height: chartHeight }} className="sc-empty">Loading chart…</div>}>
            <ScanChart symbol={symbol} timeframe={tf} fetcher={fetcher} detail={detail} opps={snap?.opportunities} selected={sel} theme={theme} height={chartHeight} compact={!wide} />
          </React.Suspense>
        )
        : (
          <div className="sc-tv" style={{ height: chartHeight }}>
            <TradingViewFrame symbol={symbol} timeframe={tf} theme={theme} />
          </div>
        )}
      {engine === 'tv' && <p className="sc-fine">TradingView draws its own chart, so scanner levels and setups can't appear on it. Switch back to “Scanner” to see them.</p>}
      {bias && (
        <div className="sc-biasdetail">
          <div className="sc-biashead">
            <b>{labelOf(symbol)} bias</b>
            <span className={`sc-pill sc-bc-${BIAS_TONE[bias.label]}`}>{bias.label} {bias.score > 0 ? '+' : ''}{bias.score}</span>
          </div>
          <Meter score={bias.score} />
          <div className="sc-comps">
            {bias.components.map((c) => (
              <div key={c.label}><span>{c.label} <small>({c.weightPct}%)</small></span><b className={c.value >= 0 ? 'sc-pos' : 'sc-neg'}>{c.value > 0 ? '+' : ''}{c.value}</b></div>
            ))}
          </div>
          <p className="sc-fine">{bias.agreement}. Bias blends trend, the statistical forecast and live setups into one number from −100 to +100.</p>
        </div>
      )}
      {read && (
        <div className="sc-readout">
          <div><small>Trend</small><b className={`sc-t${read.trend}`}>{read.trend}</b></div>
          <div><small>RSI</small><b>{read.rsi ?? '—'}</b></div>
          <div><small>Volatility</small><b>{read.squeeze ? 'Squeeze' : `${read.atrPct}% ATR`}</b></div>
          <div><small>Last candle</small><b className="sc-small">{read.lastCandle}</b></div>
          <div className="sc-span"><small>At levels, price has…</small><b className="sc-small">{read.levelReaction?.n ? `bounced ${pct(read.levelReaction.bouncePct)} · broken ${pct(read.levelReaction.breakPct)} of the time (${read.levelReaction.n} tests)` : 'not enough history yet'}</b></div>
          <div className="sc-span"><small>Next 12 bars</small><b className="sc-small">{read.forecast ? `${pct(read.forecast.probUp)} chance higher · middle-50% range ${dec(read.forecast.p25)}–${dec(read.forecast.p75)}` : '—'}</b></div>
        </div>
      )}
      {symbolOpps.length > 0 && !wide && (
        <div className="sc-mini">
          <small className="sc-label">Setups on {labelOf(symbol)}</small>
          {symbolOpps.slice(0, 4).map((o) => (
            <button key={o.id} type="button" onClick={() => { setTf(o.timeframe); setSel(o); }} className={sel?.id === o.id ? 'on' : ''}>
              <span className={`sc-grade sc-g${o.grade}`}>{o.grade}</span>{o.direction} {o.timeframe} · {o.setupLabel}
            </button>
          ))}
        </div>
      )}
      <p className="sc-fine">Green S = support, red R = resistance (the number is how many times it held). Blue dotted lines mark the middle-50% range price covered over 12 bars in similar trends — a statistical range, not a promise.</p>
    </section>
  );

  const marketsPanel = (
    <section className="sc-panel" aria-label="Markets">
      <div className="sc-mkts">
        {symbols.map((s) => <MarketCard key={s} symbol={s} label={labelOf(s)} snap={snap} onPick={pickMarket} risk={newsRisk(news, s, now || Date.now())} />)}
      </div>
    </section>
  );

  return (
    <div className="sc">
      {header}
      {err && <div className="sc-banner" role="alert">Scanner unavailable: {err}</div>}
      {snap && snap.enabled === false && <div className="sc-banner">The scanner is switched off on the server.</div>}
      {wide ? (
        <div className="sc-grid">
          <div className="sc-col">{chartPanel}{marketsPanel}</div>
          <div className="sc-col sc-sticky">{setupsPanel}</div>
        </div>
      ) : (
        <>
          <div className="sc-views" role="tablist" aria-label="Scanner views">
            {[['setups', `Setups${counts.A + counts.B + counts.C ? ` (${counts.A + counts.B + counts.C})` : ''}`], ['chart', 'Chart'], ['markets', 'Markets']].map(([k, l]) => (
              <button key={k} type="button" role="tab" aria-selected={view === k} className={view === k ? 'on' : ''} onClick={() => setView(k)}>{l}</button>
            ))}
          </div>
          {view === 'setups' && setupsPanel}
          {view === 'chart' && chartPanel}
          {view === 'markets' && marketsPanel}
        </>
      )}
      <Toast o={toast} onOpen={pick} onClose={closeToast} />
    </div>
  );
}

/** One-line live summary for the Home screen. */
export function ScannerStrip({ fetcher, onOpen }) {
  const { snap } = useScanner(fetcher, true, 30000);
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
