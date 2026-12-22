import React, { useMemo, useState } from 'react';
import { usePoll } from '../lib/usePoll.js';
import './edge.css';

const TFS = ['M15', 'H1', 'H4', 'D1'];
const pct = (x, d = 0) => (x == null ? '—' : `${(x * 100).toFixed(d)}%`);
const r2 = (x) => (x == null ? '—' : `${x > 0 ? '+' : ''}${x.toFixed(2)}R`);

/** The one-sentence reading of a row, in plain English. Pure, so it is unit-tested. */
export function explainCell(c, label = (s) => s) {
  const where = c.symbol === 'ALL' ? 'across all markets' : `on ${label(c.symbol)}`;
  const base = c.baselineHitRate == null ? null : pct(c.baselineHitRate);
  let s = `${c.n} past ${c.direction === 'BUY' ? 'buy' : 'sell'} setups ${where} (${c.timeframe}) reached their target ${pct(c.hitRate)} of the time`
    + ` (95% range ${pct(c.ci95?.[0])} to ${pct(c.ci95?.[1])}).`;
  if (base) s += ` Entering at random reaches it ${base} of the time.`;
  if (c.pValue != null) {
    const chance = c.pValue < 0.001 ? 'under 0.1%' : pct(c.pValue, 1);
    s += ` If there were no edge, a result this good would show up by luck about ${chance} of the time.`;
  }
  if (c.survivor) s += ' It passes the multiple-testing check and is positive in both halves of its history.';
  else if (c.stable === false) s += ' It was not positive in both halves of its history, so it is not trusted.';
  else if (c.verdict === 'supportive') s += ' It looks good alone, but with this many combinations tested, luck can produce results like this.';
  return s;
}

export function verdictLine(fam) {
  if (!fam) return null;
  if (!fam.tested) return { tone: 'dim', text: 'Not enough past trades yet to test anything. The scanner is still collecting history.' };
  if (fam.survivors === 0) {
    return { tone: 'warn', text: `None of the ${fam.tested} setups tested clears the bar yet. ${fam.looksGood} look good alone, but that is what luck produces when you test this many. Treat grades as descriptive, not proven.` };
  }
  return { tone: 'good', text: `${fam.survivors} of ${fam.tested} setups hold up after correcting for luck. ${fam.looksGood} looked good alone, so ${Math.max(0, fam.looksGood - fam.survivors)} were probably chance.` };
}

function Bar({ c }) {
  const lo = (c.ci95?.[0] ?? 0) * 100;
  const hi = (c.ci95?.[1] ?? 0) * 100;
  return (
    <span className="eg-bar" role="img" aria-label={`Hit rate ${pct(c.hitRate)}, range ${pct(c.ci95?.[0])} to ${pct(c.ci95?.[1])}, random ${pct(c.baselineHitRate)}`}>
      <i className="eg-range" style={{ left: `${lo}%`, width: `${Math.max(1, hi - lo)}%` }} />
      {c.baselineHitRate != null && <i className="eg-base" style={{ left: `${c.baselineHitRate * 100}%` }} title="Random entry" />}
      <i className="eg-dot" style={{ left: `${(c.hitRate ?? 0) * 100}%` }} />
    </span>
  );
}

function Row({ c, label, open, onToggle }) {
  const tone = c.survivor ? 'good' : c.verdict === 'supportive' ? 'warn' : 'dim';
  return (
    <li className={`eg-row eg-${tone}${open ? ' open' : ''}`}>
      <button type="button" className="eg-line" aria-expanded={open} onClick={onToggle}>
        <span className="eg-id">
          <b>{c.label}</b>
          <span className={`eg-side ${c.direction === 'BUY' ? 'buy' : 'sell'}`}>{c.direction}</span>
          <span className="eg-where">{c.symbol === 'ALL' ? 'All markets' : label(c.symbol)} · {c.timeframe}</span>
        </span>
        <Bar c={c} />
        <span className="eg-num"><small>Hit rate</small>{pct(c.hitRate)}</span>
        <span className="eg-num"><small>Avg result</small><em className={c.expectancyR > 0 ? 'up' : 'down'}>{r2(c.expectancyR)}</em></span>
        <span className="eg-num"><small>Trades</small>{c.n}</span>
        <span className="eg-badge">
          {c.survivor ? <b className="good">Survives luck test</b> : c.verdict === 'supportive' ? <b className="warn">Looks good, unproven</b> : <b className="dim">No edge shown</b>}
        </span>
      </button>
      {open && <p className="eg-explain">{explainCell(c, label)}</p>}
    </li>
  );
}

export default function EdgeTab({ fetcher, labelOf = (s) => s }) {
  const { data, error, loading, refresh } = usePoll(fetcher, '/api/edge', { everyMs: 60_000 });
  const [view, setView] = useState('market'); // market | pooled
  const [tf, setTf] = useState('ALL');
  const [market, setMarket] = useState('ALL');
  const [only, setOnly] = useState(false);
  const [openKey, setOpenKey] = useState(null);

  const source = view === 'pooled' ? data?.pooled : data?.cells;
  const fam = view === 'pooled' ? data?.pooledFamily : data?.family;
  const markets = useMemo(() => [...new Set((data?.cells || []).map((c) => c.symbol))].sort(), [data]);
  const rows = useMemo(() => (source || []).filter((c) =>
    (tf === 'ALL' || c.timeframe === tf) && (market === 'ALL' || view === 'pooled' || c.symbol === market) && (!only || c.survivor)),
  [source, tf, market, only, view]);
  const verdict = verdictLine(fam);

  if (loading && !data) return <div className="eg"><div className="eg-skel" role="status"><i /><i /><i /><span className="eg-sr">Loading edge report</span></div></div>;
  if (error && !data) return <div className="eg"><div className="eg-empty" role="alert"><b>Could not load the edge report</b><p>{error}</p><button type="button" onClick={refresh}>Try again</button></div></div>;
  if (data && data.enabled === false) return <div className="eg"><div className="eg-empty"><b>The scanner is switched off</b><p>The edge report is built from the scanner's history, so it has nothing to show.</p></div></div>;

  return (
    <div className="eg">
      <header className="eg-top">
        <h2>Edge Lab</h2>
        <p>What actually works, and what only looks like it works.</p>
      </header>

      {verdict && <div className={`eg-verdict ${verdict.tone}`} role="status">{verdict.text}</div>}

      <div className="eg-tiles" aria-label="Summary">
        <div><small>Setups tested</small><b>{fam?.tested ?? 0}</b></div>
        <div><small>Look good alone</small><b className="warn">{fam?.looksGood ?? 0}</b></div>
        <div><small>Survive the luck test</small><b className="good">{fam?.survivors ?? 0}</b></div>
      </div>

      <div className="eg-controls" role="toolbar" aria-label="Edge filters">
        <div className="eg-seg" role="group" aria-label="View">
          <button type="button" aria-pressed={view === 'market'} onClick={() => setView('market')}>By market</button>
          <button type="button" aria-pressed={view === 'pooled'} onClick={() => setView('pooled')}>All markets pooled</button>
        </div>
        <div className="eg-chips" role="group" aria-label="Timeframe">
          {['ALL', ...TFS].map((t) => <button key={t} type="button" aria-pressed={tf === t} onClick={() => setTf(t)}>{t === 'ALL' ? 'Any timeframe' : t}</button>)}
        </div>
        {view === 'market' && (
          <label className="eg-select">
            <span>Market</span>
            <select value={market} onChange={(e) => setMarket(e.target.value)}>
              <option value="ALL">All markets</option>
              {markets.map((m) => <option key={m} value={m}>{labelOf(m)}</option>)}
            </select>
          </label>
        )}
        <button type="button" className="eg-toggle" aria-pressed={only} onClick={() => setOnly((v) => !v)}>Survivors only</button>
      </div>

      {rows.length === 0 ? (
        <div className="eg-empty">
          <b>{only ? 'No setup passes the luck test with these filters' : 'Nothing to show yet'}</b>
          <p>{only ? 'That is a real result, not an error. Turn the filter off to see what was tested.' : 'The scanner is still building its history. This fills in as bars close.'}</p>
          {only && <button type="button" onClick={() => setOnly(false)}>Show everything tested</button>}
        </div>
      ) : (
        <>
          <div className="eg-head" aria-hidden="true"><span>Setup</span><span>Hit rate, with range and random entry</span><span>Hit</span><span>Avg</span><span>Trades</span><span>Verdict</span></div>
          <ul className="eg-list">
            {rows.slice(0, 80).map((c) => {
              const k = `${c.symbol}:${c.timeframe}:${c.setup}:${c.direction}`;
              return <Row key={k} c={c} label={labelOf} open={openKey === k} onToggle={() => setOpenKey(openKey === k ? null : k)} />;
            })}
          </ul>
          {rows.length > 80 && <p className="eg-more">Showing the 80 strongest of {rows.length}. Narrow the filters to see the rest.</p>}
        </>
      )}
      <p className="eg-foot">{data?.disclosure}</p>
    </div>
  );
}
