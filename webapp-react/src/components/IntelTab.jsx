import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useScanner } from './ScannerTab.jsx';
import { SPECS, portfolioHeat, positionSize } from '../lib/risk.js';
import './scanner.css';
import './intel.css';

const VIEWS = [['overview', 'Overview'], ['corr', 'Correlation'], ['edge', 'Edge Lab'], ['risk', 'Risk desk']];
const pct1 = (x) => (x == null ? '—' : `${(x * 100).toFixed(x < 0.1 ? 1 : 0)}%`);
const sgn = (x, d = 2) => (x == null ? '—' : `${x > 0 ? '+' : ''}${x.toFixed(d)}`);
const money = (x) => (x == null || !Number.isFinite(x) ? '—' : x.toLocaleString(undefined, { maximumFractionDigits: x >= 100 ? 0 : 2 }));
const mins = (m) => {
  if (m == null) return '—';
  const v = Math.max(0, Math.round(m));
  if (v < 60) return `${v}m`;
  if (v < 1440) return `${Math.floor(v / 60)}h ${v % 60}m`;
  return `${Math.floor(v / 1440)}d ${Math.floor((v % 1440) / 60)}h`;
};
const fmtLots = (l) => (l >= 0.1 ? l.toFixed(2) : l.toFixed(3));        // 0.20, 1.50, 0.035
const STORE = 'omnicee.riskdesk.v1';
const loadRisk = () => {
  try { return { balance: 10000, riskPct: 1, ...(JSON.parse(localStorage.getItem(STORE) || '{}')) }; } catch (_) { return { balance: 10000, riskPct: 1 }; }
};

/** Polls an endpoint on an interval; keeps the last good value if a poll fails. */
function usePoll(fetcher, path, everyMs, enabled = true) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    if (!enabled || !path) return undefined;
    let dead = false;
    setData(null);
    const go = async () => {
      try {
        const j = await fetcher(path, 20000);
        if (!dead) { setData(j); setErr(null); }
      } catch (e) { if (!dead && !e?.soft) setErr(String(e?.message || e)); }
    };
    go();
    const id = setInterval(go, everyMs);
    return () => { dead = true; clearInterval(id); };
  }, [fetcher, path, everyMs, enabled]);
  return { data, err };
}

/* ---------------------------------------------------------------- overview */
function SessionStrip({ s, asOf, now }) {
  if (!s) return null;
  const drift = Math.max(0, (now - asOf) / 60000);
  return (
    <section className="in-card" aria-label="Trading sessions">
      <header className="in-cardhead">
        <b>Sessions</b>
        <span className={`sc-pill ${s.liquidity === 'peak' || s.liquidity === 'high' ? 'sc-good' : s.liquidity === 'thin' ? 'sc-bad' : 'sc-warn'}`}>
          {s.fxWeekend ? 'FX weekend' : `${s.liquidity} liquidity`}
        </span>
      </header>
      <div className="in-sessions">
        {s.sessions.map((x) => (
          <div key={x.name} className={`in-session${x.open ? ' is-open' : ''}`}>
            <span className="in-dot" aria-hidden="true" />
            <b>{x.name}</b>
            <small>{x.open ? `closes in ${mins(x.minutes - drift)}` : `opens in ${mins(x.minutes - drift)}`}</small>
          </div>
        ))}
      </div>
      <p className="sc-fine">{s.overlap ? `${s.overlap} overlap is the most liquid part of the FX day. ` : ''}Crypto trades around the clock.</p>
    </section>
  );
}

function RiskGauge({ risk }) {
  if (!risk) return null;
  const score = risk.score;
  const tone = risk.label === 'RISK-ON' ? 'up' : risk.label === 'RISK-OFF' ? 'down' : 'flat';
  return (
    <section className="in-card" aria-label="Risk regime">
      <header className="in-cardhead">
        <b>Risk regime</b>
        <span className={`in-label in-${tone}`}>{risk.label}{score != null ? ` ${sgn(score, 0)}` : ''}</span>
      </header>
      {score == null ? <p className="sc-fine">Not enough history yet.</p> : (
        <>
          <span className="sc-meter" role="img" aria-label={`Risk score ${score}`}>
            <i className={score >= 0 ? 'up' : 'down'} style={{ left: score >= 0 ? '50%' : `${50 - Math.abs(score) / 2}%`, width: `${Math.abs(score) / 2}%` }} />
          </span>
          <ul className="in-comps">
            {risk.components.slice(0, 5).map((c) => (
              <li key={c.symbol}>
                <span><b>{c.symbol}</b> <small>{c.why}</small></span>
                <b className={c.contribution >= 0 ? 'sc-pos' : 'sc-neg'}>{sgn(c.contribution)}</b>
              </li>
            ))}
          </ul>
          <p className="sc-fine">Blends the standardised 5-day moves of {risk.components.length} markets ({Math.round(risk.coverage * 100)}% coverage). Dollar and gold strength count as risk-off.</p>
        </>
      )}
    </section>
  );
}

function Strength({ strength }) {
  const [win, setWin] = useState('h24');
  const cur = strength?.[win]?.currencies || [];
  const max = Math.max(0.0001, ...cur.map((c) => Math.abs(c.strength)));
  return (
    <section className="in-card" aria-label="Currency strength">
      <header className="in-cardhead">
        <b>Currency strength</b>
        <div className="sc-seg" role="group" aria-label="Window">
          {[['h24', '24h'], ['d5', '5d']].map(([k, l]) => <button key={k} type="button" aria-pressed={win === k} className={win === k ? 'on' : ''} onClick={() => setWin(k)}>{l}</button>)}
        </div>
      </header>
      {cur.length === 0 ? <p className="sc-fine">Waiting for EUR/USD, GBP/USD and USD/JPY history.</p> : (
        <ul className="in-bars">
          {cur.map((c) => (
            <li key={c.ccy}>
              <b>{c.ccy}</b>
              <span className="in-track"><i className={c.strength >= 0 ? 'up' : 'down'} style={{ [c.strength >= 0 ? 'left' : 'right']: '50%', width: `${(Math.abs(c.strength) / max) * 50}%` }} /></span>
              <small className={c.strength >= 0 ? 'sc-pos' : 'sc-neg'}>{sgn(c.strength)}%</small>
            </li>
          ))}
        </ul>
      )}
      <p className="sc-fine">Each currency's move against USD, centred on the basket: strong means strong relative to the others, not just up.</p>
    </section>
  );
}

function Movers({ movers, labelOf }) {
  return (
    <section className="in-card" aria-label="Market movers">
      <header className="in-cardhead"><b>Movers</b><small className="sc-dimtxt">24h · 5d · unusualness</small></header>
      {!movers?.length ? <p className="sc-fine">Waiting for history.</p> : (
        <ul className="in-movers">
          {movers.map((m) => (
            <li key={m.symbol}>
              <b>{labelOf(m.symbol)}</b>
              <span className={m.chg24h >= 0 ? 'sc-pos' : 'sc-neg'}>{sgn(m.chg24h)}%</span>
              <span className={m.chg5d >= 0 ? 'sc-pos' : 'sc-neg'}>{sgn(m.chg5d)}%</span>
              {m.z5d != null && Math.abs(m.z5d) >= 2 ? <span className="sc-pill sc-warn">{sgn(m.z5d, 1)}σ</span> : <small className="sc-dimtxt">{m.z5d == null ? '' : `${sgn(m.z5d, 1)}σ`}</small>}
            </li>
          ))}
        </ul>
      )}
      <p className="sc-fine">σ compares the 5-day move with that market's own history; ±2σ or more is unusual for it.</p>
    </section>
  );
}

function Vol({ vol, labelOf }) {
  const rows = Object.entries(vol || {}).sort((a, b) => b[1].percentile - a[1].percentile);
  return (
    <section className="in-card" aria-label="Volatility">
      <header className="in-cardhead"><b>Volatility regime</b></header>
      {rows.length === 0 ? <p className="sc-fine">Waiting for history.</p> : (
        <ul className="in-bars">
          {rows.map(([s, v]) => (
            <li key={s}>
              <b>{labelOf(s)}</b>
              <span className="in-track"><i className={v.label === 'extreme' || v.label === 'elevated' ? 'down' : 'up'} style={{ left: 0, width: `${v.percentile}%` }} /></span>
              <small className={v.label === 'extreme' ? 'sc-neg' : v.label === 'quiet' ? 'sc-dimtxt' : ''}>{v.label}</small>
            </li>
          ))}
        </ul>
      )}
      <p className="sc-fine">Bar = where today's ATR sits among the last ~250 hourly readings for that market.</p>
    </section>
  );
}

/* ------------------------------------------------------------- correlation */
const corrColor = (r) => (r == null ? 'transparent' : r >= 0 ? `rgba(86,199,168,${Math.min(0.85, Math.abs(r) * 0.85)})` : `rgba(238,117,102,${Math.min(0.85, Math.abs(r) * 0.85)})`);

function Correlation({ corr, labelOf }) {
  if (!corr?.symbols?.length) return <div className="sc-empty">Not enough overlapping history to compute correlations yet.</div>;
  const { symbols, matrix } = corr;
  return (
    <div className="in-stack">
      <section className="in-card" aria-label="Correlation matrix">
        <header className="in-cardhead"><b>Return correlation</b><small className="sc-dimtxt">last {corr.lookback} hourly bars</small></header>
        <div className="in-matrixwrap">
          <table className="in-matrix">
            <thead><tr><th scope="col" />{symbols.map((s) => <th key={s} scope="col">{labelOf(s)}</th>)}</tr></thead>
            <tbody>
              {symbols.map((a, i) => (
                <tr key={a}>
                  <th scope="row">{labelOf(a)}</th>
                  {symbols.map((b, j) => (
                    <td key={b} style={{ background: corrColor(matrix[i][j]) }} title={`${a} vs ${b}: ${matrix[i][j] ?? 'not enough overlap'}`}>
                      {matrix[i][j] == null ? '·' : i === j ? '' : matrix[i][j].toFixed(2)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="sc-fine">Green = move together, red = move opposite. Only bars where both markets traded are compared, so weekend crypto does not distort FX.</p>
      </section>
      <section className="in-card" aria-label="Concentration warnings">
        <header className="in-cardhead"><b>What this means for your book</b></header>
        {corr.clusters.length === 0 && corr.notable.length === 0
          ? <p className="sc-fine">No pair is strongly correlated right now: positions in different markets are reasonably independent bets.</p>
          : (
            <>
              {corr.clusters.map((c) => <p key={c.join()} className="in-warn"><b>{c.map(labelOf).join(' + ')}</b> are effectively the same bet right now (|r| ≥ 0.7). Holding them together multiplies risk instead of spreading it.</p>)}
              <ul className="in-pairs">
                {corr.notable.map((p) => (
                  <li key={`${p.a}${p.b}`}><b>{labelOf(p.a)} / {labelOf(p.b)}</b><span className={p.r >= 0 ? 'sc-pos' : 'sc-neg'}>{sgn(p.r)}</span><small>{p.n} bars</small></li>
                ))}
              </ul>
            </>
          )}
      </section>
    </div>
  );
}

/* ---------------------------------------------------------------- edge lab */
const VERDICT = { supportive: ['Edge', 'good'], mixed: ['Mixed', 'warn'], unsupported: ['No edge', 'bad'], insufficient: ['Too few', 'dim'] };

function EdgeLab({ fetcher, labelOf }) {
  const [tf, setTf] = useState('H1');
  const [side, setSide] = useState('L');
  const [sel, setSel] = useState(null);
  const { data, err } = usePoll(fetcher, `/api/edge-matrix?timeframe=${tf}`, 60000);
  const { data: fdr } = usePoll(fetcher, '/api/edge', 60000);
  // cells that survive the false-discovery test AND are stable across both halves of history
  const survivors = useMemo(() => new Set((fdr?.cells || []).filter((c) => c.survivor).map((c) => `${c.symbol}|${c.setup}|${c.direction}|${c.timeframe}`)
    .concat((fdr?.pooled || []).filter((c) => c.survivor).map((c) => `*|${c.setup}|${c.direction}|${c.timeframe}`))), [fdr]);
  const proof = (sym, setup) => ({ survivor: survivors.has(`${sym}|${setup}|${side === 'L' ? 'BUY' : 'SELL'}|${tf}`),
    row: (fdr?.cells || []).find((c) => c.symbol === (sym === '*' ? 'ALL' : sym) && c.setup === setup && c.direction === (side === 'L' ? 'BUY' : 'SELL') && c.timeframe === tf)
      || (sym === '*' ? (fdr?.pooled || []).find((c) => c.setup === setup && c.direction === (side === 'L' ? 'BUY' : 'SELL') && c.timeframe === tf) : null) });
  if (err) return <div className="sc-banner" role="alert">Edge Lab unavailable: {err}</div>;
  const cell = (c) => c?.[side];
  const detail = sel ? (sel.symbol === '*' ? data?.pooled?.[sel.setup] : data?.cells?.[sel.symbol]?.[sel.setup])?.[side] : null;
  const setupLabel = data?.setups?.find((s) => s.key === sel?.setup)?.label;
  return (
    <div className="in-stack">
      <div className="sc-bar">
        <div className="sc-seg" role="group" aria-label="Timeframe">
          {(data?.timeframes || ['M15', 'H1', 'H4', 'D1']).map((x) => <button key={x} type="button" aria-pressed={x === tf} className={x === tf ? 'on' : ''} onClick={() => { setTf(x); setSel(null); }}>{x}</button>)}
        </div>
        <div className="sc-seg" role="group" aria-label="Direction">
          {[['L', 'Buy setups'], ['S', 'Sell setups']].map(([k, l]) => <button key={k} type="button" aria-pressed={k === side} className={k === side ? 'on' : ''} onClick={() => setSide(k)}>{l}</button>)}
        </div>
      </div>
      {fdr?.family && (
        <section className="in-card in-fdr" aria-label="Multiple-testing check">
          <header className="in-cardhead"><b>How much of this is luck?</b></header>
          <p className="sc-fine"><b>{fdr.family.tested}</b> setup/market/timeframe combinations have enough history to test. <b>{fdr.family.looksGood}</b> look good on their own, but testing that many guarantees some look good by chance. Only <b className={fdr.family.survivors ? 'sc-pos' : 'sc-neg'}>{fdr.family.survivors}</b> survive a false-discovery correction and stay positive in both halves of history (marked ★).</p>
          <p className="sc-fine">{fdr.disclosure}</p>
        </section>
      )}
      {!data ? <div className="sc-empty">Loading the edge study…</div> : data.symbols.length === 0 ? <div className="sc-empty">No history analysed yet for this timeframe.</div> : (
        <section className="in-card" aria-label="Edge matrix">
          <div className="in-matrixwrap">
            <table className="in-edge">
              <thead><tr><th scope="col">Setup</th>{data.symbols.map((s) => <th key={s} scope="col">{labelOf(s)}</th>)}<th scope="col">All</th></tr></thead>
              <tbody>
                {data.setups.map((st) => (
                  <tr key={st.key}>
                    <th scope="row">{st.label}</th>
                    {[...data.symbols, '*'].map((sym) => {
                      const c = cell(sym === '*' ? data.pooled[st.key] : data.cells[sym]?.[st.key]);
                      const [, tone] = VERDICT[c?.verdict] || VERDICT.insufficient;
                      const on = sel?.setup === st.key && sel?.symbol === sym;
                      const star = proof(sym, st.key).survivor;
                      return (
                        <td key={sym}>
                          <button type="button" className={`in-cell in-v-${tone}${on ? ' on' : ''}`} onClick={() => setSel({ setup: st.key, symbol: sym })}
                            aria-label={`${st.label} ${sym === '*' ? 'all markets' : sym}: ${c?.n || 0} cases, ${VERDICT[c?.verdict]?.[0] || 'too few'}${star ? ', passes the false-discovery test' : ''}`}>
                            <b>{c?.n >= 15 ? pct1(c.hitRate) : '·'}{star ? ' ★' : ''}</b><small>{c?.n || 0}</small>
                          </button>
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="in-legend">{Object.values(VERDICT).map(([l, t]) => <span key={l} className={`sc-pill sc-${t}`}>{l}</span>)}<small className="sc-dimtxt">cell = hit rate · number of past cases</small></div>
        </section>
      )}
      {detail && (
        <section className="in-card in-detail" aria-live="polite">
          <header className="in-cardhead">
            <b>{setupLabel} · {side === 'L' ? 'Buy' : 'Sell'} · {sel.symbol === '*' ? 'all markets' : labelOf(sel.symbol)} {tf}</b>
            <span className={`sc-pill sc-${(VERDICT[detail.verdict] || VERDICT.insufficient)[1]}`}>{(VERDICT[detail.verdict] || VERDICT.insufficient)[0]}</span>
          </header>
          {detail.n === 0 ? <p className="sc-fine">This setup never occurred in the loaded history.</p> : (
            <>
              <div className="in-kpis">
                <div><small>Past cases</small><b>{detail.n}</b></div>
                <div><small>Hit target first</small><b>{pct1(detail.hitRate)}</b></div>
                <div><small>Random entry</small><b>{pct1(detail.baselineHitRate)}</b></div>
                <div><small>Avg result</small><b className={detail.expectancyR >= 0 ? 'sc-pos' : 'sc-neg'}>{sgn(detail.expectancyR)}R</b></div>
              </div>
              <p className="sc-fine">Likely true hit rate {pct1(detail.ci95?.[0])}–{pct1(detail.ci95?.[1])}. Edge versus random entry: <b className={detail.edgeR >= 0 ? 'sc-pos' : 'sc-neg'}>{sgn(detail.edgeR)}R per trade</b>.
                {detail.verdict === 'unsupported' && ' History does not back this setup here — the scanner will not rank it highly.'}
                {detail.verdict === 'insufficient' && ' Too few past cases to judge: treat any signal from it as unproven.'}</p>
              {(() => {
                const pr = proof(sel.symbol, sel.setup);
                if (pr.survivor) return <p className="in-note in-ok">★ Passes the false-discovery test and is positive in both halves of its history{pr.row?.pValue != null ? ` (p = ${pr.row.pValue.toFixed(4)})` : ''}.</p>;
                if (detail.verdict === 'supportive') return <p className="in-warn">Looks good on its own, but does <b>not</b> survive the false-discovery correction: with this many combinations tested, it may be luck.</p>;
                return null;
              })()}
            </>
          )}
        </section>
      )}
      <p className="sc-fine">{data?.tradeDefinition}. Most cells will show no edge — that is expected, and it is the point: this lab shows where evidence exists and where it does not, so capital is not committed on hope.</p>
    </div>
  );
}

/* --------------------------------------------------------------- risk desk */
function RiskDesk({ fetcher, labelOf, corr }) {
  const { snap } = useScanner(fetcher, true, 8000);
  const [cfg, setCfg] = useState(loadRisk);
  const [manual, setManual] = useState({ symbol: 'EURUSD', entry: '', stop: '' });
  useEffect(() => { try { localStorage.setItem(STORE, JSON.stringify(cfg)); } catch (_) { /* private mode */ } }, [cfg]);
  const num = (v) => (v === '' ? NaN : Number(v));
  const setups = useMemo(() => (snap?.opportunities || []).filter((o) => o.confirmed && (o.grade === 'A' || o.grade === 'B')).slice(0, 12), [snap]);
  const sized = useMemo(() => setups.map((o) => ({ o, s: positionSize({ symbol: o.symbol, balance: num(cfg.balance), riskPct: num(cfg.riskPct), entry: o.entry, stop: o.stop, target1: o.target1, target2: o.target2 }) })), [setups, cfg]);
  const heat = useMemo(() => portfolioHeat(setups, corr, ((num(cfg.balance) || 0) * (num(cfg.riskPct) || 0)) / 100), [setups, corr, cfg]);
  const man = positionSize({ symbol: manual.symbol, balance: num(cfg.balance), riskPct: num(cfg.riskPct), entry: num(manual.entry), stop: num(manual.stop) });
  const field = (label, key, step) => (
    <label className="in-field"><span>{label}</span>
      <input inputMode="decimal" type="number" step={step} min="0" value={cfg[key]} onChange={(e) => setCfg((c) => ({ ...c, [key]: e.target.value }))} />
    </label>
  );
  return (
    <div className="in-stack">
      <section className="in-card" aria-label="Account settings">
        <header className="in-cardhead"><b>Your account</b><small className="sc-dimtxt">saved on this device</small></header>
        <div className="in-form">{field('Balance (USD)', 'balance', '100')}{field('Risk per trade (%)', 'riskPct', '0.1')}</div>
        <p className="sc-fine">Each position is sized so that being stopped out loses exactly this share of the balance, before slippage and fees.</p>
      </section>

      <section className="in-card" aria-label="Portfolio heat">
        <header className="in-cardhead"><b>Portfolio heat</b><small className="sc-dimtxt">if you took every A/B setup now</small></header>
        {heat.n === 0 ? <p className="sc-fine">No confirmed A or B setups at the moment.</p> : (
          <>
            <div className="in-kpis">
              <div><small>Setups</small><b>{heat.n}</b></div>
              <div><small>Nominal risk</small><b>${money(heat.nominalUsd)}</b></div>
              <div><small>Effective risk</small><b>${money(heat.effectiveUsd)}</b></div>
              <div><small>Concentration</small><b>{heat.concentration == null ? '—' : `${Math.round(heat.concentration * 100)}%`}</b></div>
            </div>
            {heat.sameBet.map((p) => <p key={p.a + p.b} className="in-warn"><b>{labelOf(p.a)}</b> and <b>{labelOf(p.b)}</b> would be the same bet (correlation {sgn(p.effective)}): you are risking more than the per-trade figure suggests.</p>)}
            {heat.hedges.map((p) => <p key={p.a + p.b} className="sc-fine"><b>{labelOf(p.a)}</b> and <b>{labelOf(p.b)}</b> offset each other (hedge).</p>)}
            {heat.unknownPairs > 0 && <p className="sc-fine">{heat.unknownPairs} pair(s) have no correlation data yet and are treated as independent, which understates risk.</p>}
            <p className="sc-fine">Effective risk accounts for correlation and direction: 100% concentration means all trades are one bet; lower means diversified or hedged.</p>
          </>
        )}
      </section>

      <section className="in-card" aria-label="Sized setups">
        <header className="in-cardhead"><b>Position sizes for live setups</b></header>
        {sized.length === 0 ? <p className="sc-fine">Confirmed A and B setups appear here with exact sizes.</p> : (
          <ul className="in-sizes">
            {sized.map(({ o, s }) => (
              <li key={o.id} className={o.direction === 'BUY' ? 'is-buy' : 'is-sell'}>
                <div className="in-sizehead"><span className={`sc-grade sc-g${o.grade}`}>{o.grade}</span><b>{o.direction} {labelOf(o.symbol)} {o.timeframe}</b><small>{o.setupLabel}</small></div>
                {s.ok ? (
                  <div className="in-kpis">
                    <div><small>Size</small><b>{s.units >= 100 ? money(s.units) : s.units.toFixed(3)} {s.unit}</b></div>
                    <div><small>Lots</small><b>{fmtLots(s.lots)}</b></div>
                    <div><small>Risk · reward T1</small><b><span className="sc-neg">−${money(s.riskUsd)}</span> / <span className="sc-pos">+${money(s.reward1Usd)}</span></b></div>
                    <div><small>Notional · leverage</small><b>${money(s.notionalUsd)} · {s.leverage.toFixed(1)}×</b></div>
                  </div>
                ) : <p className="sc-fine">{s.error}</p>}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="in-card" aria-label="Manual calculator">
        <header className="in-cardhead"><b>Size any trade</b></header>
        <div className="in-form">
          <label className="in-field"><span>Market</span>
            <select value={manual.symbol} onChange={(e) => setManual((m) => ({ ...m, symbol: e.target.value }))}>{Object.keys(SPECS).map((k) => <option key={k} value={k}>{SPECS[k].label}</option>)}</select></label>
          <label className="in-field"><span>Entry price</span><input inputMode="decimal" type="number" step="any" value={manual.entry} onChange={(e) => setManual((m) => ({ ...m, entry: e.target.value }))} /></label>
          <label className="in-field"><span>Stop price</span><input inputMode="decimal" type="number" step="any" value={manual.stop} onChange={(e) => setManual((m) => ({ ...m, stop: e.target.value }))} /></label>
        </div>
        {manual.entry === '' || manual.stop === '' ? <p className="sc-fine">Enter an entry and a stop to size the trade.</p>
          : man.ok ? (
            <div className="in-kpis">
              <div><small>Size</small><b>{man.units >= 100 ? money(man.units) : man.units.toFixed(3)} {man.unit}</b></div>
              <div><small>Lots</small><b>{fmtLots(man.lots)}</b></div>
              <div><small>Risk</small><b className="sc-neg">${money(man.riskUsd)}</b></div>
              <div><small>Stop distance</small><b>{man.stopPct.toFixed(2)}%</b></div>
            </div>
          ) : <p className="in-warn">{man.error}</p>}
      </section>
      <p className="sc-fine">Planning figures under standard contract assumptions (see the lot sizes in the code). Confirm your venue's contract specification, margin and fees before trading. Nothing here is investment advice.</p>
    </div>
  );
}

/* --------------------------------------------------------------------- tab */
export default function IntelTab({ fetcher, symbols, labelOf = (s) => s, now }) {
  const [view, setView] = useState('overview');
  const { data: intel, err } = usePoll(fetcher, '/api/intel', 15000);
  const t = now || Date.now();
  const lab = useCallback((s) => labelOf(s), [labelOf]);
  return (
    <div className="in">
      <header className="sc-head">
        <div>
          <h1><span className="sc-live" aria-hidden="true" />Market intelligence</h1>
          <p>Cross-market context the charts alone can't show: sessions, strength, risk appetite, correlation, and where each setup has real historical edge.</p>
        </div>
      </header>
      <div className="sc-views in-views" role="tablist" aria-label="Intel views">
        {VIEWS.map(([k, l]) => <button key={k} type="button" role="tab" aria-selected={view === k} className={view === k ? 'on' : ''} onClick={() => setView(k)}>{l}</button>)}
      </div>
      {err && <div className="sc-banner" role="alert">Intel unavailable: {err}</div>}
      {intel && intel.enabled === false && <div className="sc-banner">Intel is switched off on the server.</div>}
      {view === 'overview' && (!intel
        ? <div className="sc-empty">Loading market intelligence…</div>
        : (
          <div className="in-grid">
            <SessionStrip s={intel.sessions} asOf={intel.asOf} now={t} />
            <RiskGauge risk={intel.risk} />
            <Strength strength={intel.strength} />
            <Movers movers={intel.movers} labelOf={lab} />
            <Vol vol={intel.volatility} labelOf={lab} />
          </div>
        ))}
      {view === 'corr' && (intel ? <Correlation corr={intel.correlation} labelOf={lab} /> : <div className="sc-empty">Loading…</div>)}
      {view === 'edge' && <EdgeLab fetcher={fetcher} labelOf={lab} />}
      {view === 'risk' && <RiskDesk fetcher={fetcher} labelOf={lab} corr={intel?.correlation} symbols={symbols} />}
    </div>
  );
}
