import React, { useMemo, useState } from 'react';
import { ChevronDown, ArrowUpRight } from 'lucide-react';
import './decision-desk.css';
import { buildLedger, headline, rowSummary, setupIssues, ago, LEAN_TEXT } from '../lib/explain.js';

const VERDICT_TEXT = {
  signal: 'Signal',
  live: 'Already live',
  near: 'Getting close',
  blocked: 'Held by a rule',
  error: 'Fault',
  waiting: 'Waiting',
  pending: 'Not analysed',
  closed: 'Market closed',
};

function Track({ row }) {
  const pct = row.score == null ? 0 : Math.max(0, Math.min(100, row.score));
  const notch = Math.max(0, Math.min(100, row.threshold));
  const label = row.score == null
    ? 'Not scored yet'
    : `Score ${Math.round(row.score)} out of 100. A score of ${Math.round(row.threshold)} qualifies.`;
  return (
    <span className="dk-track" role="img" aria-label={label}>
      <span className="dk-fill" style={{ width: `${pct}%` }} />
      <span className="dk-notch" style={{ left: `${notch}%` }} />
    </span>
  );
}

function Row({ row, open, onToggle, fmtPrice, fmtPct, onOpenChart, now }) {
  const mid = row.bid != null && row.ask != null ? (Number(row.bid) + Number(row.ask)) / 2 : (row.bid ?? row.ask);
  const spread = row.bid != null && row.ask != null ? Math.abs(Number(row.ask) - Number(row.bid)) : null;
  const up = row.change == null ? null : row.change >= 0;
  const checked = ago(row.at, now);
  const detailId = `dk-detail-${row.symbol}`;
  const reasons = row.reasons.filter((r) => r.tone !== 'setup');
  return (
    <li className={`dk-row dk-${row.verdict}${open ? ' is-open' : ''}`}>
      <button type="button" className="dk-rowbtn" aria-expanded={open} aria-controls={detailId} onClick={onToggle}>
        <span className="dk-mkt">
          <span className="dk-sym">{row.label}</span>
          <span className="dk-px dk-num">
            {fmtPrice(row.symbol, mid)}
            {up != null && <span className={`dk-chg ${up ? 'is-up' : 'is-down'}`}>{fmtPct(row.change)}</span>}
          </span>
          {row.lean && <span className={`dk-lean lean-${row.lean.toLowerCase()}`}>{LEAN_TEXT[row.lean]}</span>}
        </span>
        <span className="dk-verdict">
          <span className="dk-chip"><span className="dk-dot" aria-hidden="true" />{VERDICT_TEXT[row.verdict]}</span>
          <span className="dk-trackwrap">
            <Track row={row} />
            <span className="dk-score dk-num">{row.score == null ? 'no score' : `${Math.round(row.score)} / ${Math.round(row.threshold)}`}</span>
          </span>
        </span>
        <span className="dk-why">{rowSummary(row)}</span>
        <ChevronDown className="dk-chev" size={18} aria-hidden="true" />
      </button>
      <div className="dk-detailwrap" id={detailId} role="region" aria-label={`${row.label} details`}>
        <div className="dk-detail">
          {reasons.length > 0 ? (
            <ul className="dk-reasons">
              {reasons.map((r, i) => (
                <li key={i} className={`dk-reason tone-${r.tone}`}><span className="dk-rdot" aria-hidden="true" />{r.text}</li>
              ))}
            </ul>
          ) : (
            <p className="dk-quiet">{row.verdict === 'pending' ? 'The engine has not scored this market yet.' : 'Nothing is holding this market back.'}</p>
          )}
          <dl className="dk-facts">
            <div><dt>Bid</dt><dd className="dk-num">{fmtPrice(row.symbol, row.bid)}</dd></div>
            <div><dt>Ask</dt><dd className="dk-num">{fmtPrice(row.symbol, row.ask)}</dd></div>
            <div><dt>Spread</dt><dd className="dk-num">{spread == null ? '-' : fmtPrice(row.symbol, spread)}</dd></div>
            <div><dt>Prices from</dt><dd>{row.source === 'mt5_ea' ? 'MT5 broker' : (row.source || 'unknown')}</dd></div>
            <div><dt>Last checked</dt><dd>{checked || 'not yet'}</dd></div>
          </dl>
          <button type="button" className="dk-link" onClick={() => onOpenChart?.(row.symbol)}>
            Open {row.label} chart <ArrowUpRight size={15} aria-hidden="true" />
          </button>
        </div>
      </div>
    </li>
  );
}

function Pulse({ engine, feedHealth, accountBalance, quotes, now }) {
  const items = [];
  const cycle = engine?.lastCycle;
  if (engine?.bootGraceRemainingMs > 0) {
    items.push({ tone: 'warn', label: 'Analysis engine', value: `Warming up, ready in ${Math.ceil(engine.bootGraceRemainingMs / 1000)} s` });
  } else if (cycle) {
    items.push({
      tone: cycle.errors > 0 ? 'bad' : 'ok', label: 'Analysis engine',
      value: `${cycle.analyzed} markets checked in ${(cycle.durationMs / 1000).toFixed(1)} s${cycle.errors > 0 ? `, ${cycle.errors} failed` : ''}`,
      sub: ago(cycle.at, now),
    });
  } else {
    items.push({ tone: 'warn', label: 'Analysis engine', value: 'Waiting for the first cycle' });
  }
  const cb = engine?.circuitBreaker;
  if (cb) {
    const closed = String(cb.state).toUpperCase() === 'CLOSED';
    items.push({
      tone: closed ? 'ok' : 'bad', label: 'Trading limits',
      value: closed ? 'Open for new signals' : `Halted (${String(cb.state).toLowerCase()})`,
      sub: `${cb.tradesToday ?? 0} trades today, ${cb.consecLoss ?? 0} losses in a row`,
    });
  }
  const feeds = Array.isArray(feedHealth) ? feedHealth.filter((f) => f.enabled !== false) : [];
  if (feeds.length) {
    const up = feeds.filter((f) => f.connected).length;
    const down = feeds.filter((f) => !f.connected).map((f) => f.name);
    items.push({
      tone: up === feeds.length ? 'ok' : up === 0 ? 'bad' : 'warn', label: 'Data feeds',
      value: `${up} of ${feeds.length} connected`,
      sub: down.length ? `Not connected: ${down.slice(0, 3).join(', ')}${down.length > 3 ? ` and ${down.length - 3} more` : ''}` : null,
    });
  }
  const sources = [...new Set(Object.values(quotes || {}).map((q) => q?.source).filter(Boolean))];
  if (sources.length) {
    items.push({ tone: sources.includes('mt5_ea') ? 'ok' : 'warn', label: 'Prices', value: sources.includes('mt5_ea') ? 'Live from your MT5 broker' : 'From public feeds, not your broker' });
  }
  items.push({ tone: accountBalance != null ? 'ok' : 'warn', label: 'Account balance', value: accountBalance != null ? 'Synced from MT5' : 'Not synced yet' });
  return (
    <section className="dk-card dk-side" aria-labelledby="dk-pulse-h">
      <h2 id="dk-pulse-h" className="dk-h2 font-display">System health</h2>
      <ul className="dk-pulse">
        {items.map((it) => (
          <li key={it.label} className={`tone-${it.tone}`}>
            <span className="dk-pdot" aria-hidden="true" />
            <span className="dk-plabel">{it.label}</span>
            <span className="dk-pvalue">{it.value}</span>
            {it.sub && <span className="dk-psub">{it.sub}</span>}
          </li>
        ))}
      </ul>
    </section>
  );
}

function eventTime(e) {
  const raw = e.time || e.datetime || e.date || e.timestamp || e.at;
  const d = raw ? new Date(raw) : null;
  if (!d || Number.isNaN(d.getTime())) return null;
  return d.toLocaleString(undefined, { weekday: 'short', hour: '2-digit', minute: '2-digit' });
}

function Upcoming({ calendar, deskBrief }) {
  const events = (Array.isArray(calendar) ? calendar : []).slice(0, 4);
  const session = deskBrief?.session;
  return (
    <section className="dk-card dk-side" aria-labelledby="dk-up-h">
      <h2 id="dk-up-h" className="dk-h2 font-display">Coming up</h2>
      {session && <p className="dk-session">Current session: <strong>{session}</strong></p>}
      {events.length ? (
        <ul className="dk-events">
          {events.map((e, i) => (
            <li key={i}>
              <span className="dk-etitle">{e.title || e.event || e.name || 'Event'}</span>
              <span className="dk-emeta">{[e.currency || e.country, e.impact, eventTime(e)].filter(Boolean).join(', ')}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="dk-quiet">{deskBrief?.note || 'No scheduled events loaded yet. The calendar fills in once its source responds.'}</p>
      )}
    </section>
  );
}

export default function DecisionDesk({
  symbols, labelOf, fmtPrice, fmtPct, verdicts, signals, quotes, prices, changes,
  engine, feedHealth, accountBalance, deskBrief, calendar, now, onOpenChart,
}) {
  const [openSym, setOpenSym] = useState(null);
  const rows = useMemo(
    () => buildLedger({ symbols, labelOf, verdicts, signals, quotes, prices, changes }),
    [symbols, labelOf, verdicts, signals, quotes, prices, changes],
  );
  const issues = setupIssues(rows);
  const analysed = rows.filter((r) => r.verdict !== 'pending' && r.verdict !== 'error').length;
  const lastAt = rows.reduce((m, r) => Math.max(m, Number(r.at) || 0), 0);
  return (
    <div className="dk">
      <header className="dk-head">
        <h1 className="dk-title font-display">{headline(rows)}</h1>
        <p className="dk-sub">
          {analysed} of {rows.length} markets analysed{lastAt ? `, last check ${ago(lastAt, now)}` : ''}.
          {' '}The brass line on each bar marks the score a market needs to qualify.
        </p>
      </header>
      <div className="dk-grid">
        <div className="dk-main">
          {issues.length > 0 && (
            <div className="dk-setup" role="status">
              <strong>Finish setup to receive sized signals.</strong>
              <span>{issues[0].text}. Attach OmniceeEA in MT5 and it syncs on its own.</span>
            </div>
          )}
          <section className="dk-card" aria-label="Markets">
            <ul className="dk-list">
              {rows.map((row) => (
                <Row
                  key={row.symbol} row={row} now={now}
                  open={openSym === row.symbol}
                  onToggle={() => setOpenSym(openSym === row.symbol ? null : row.symbol)}
                  fmtPrice={fmtPrice} fmtPct={fmtPct} onOpenChart={onOpenChart}
                />
              ))}
            </ul>
          </section>
        </div>
        <aside className="dk-aside">
          <Pulse engine={engine} feedHealth={feedHealth} accountBalance={accountBalance} quotes={quotes} now={now} />
          <Upcoming calendar={calendar} deskBrief={deskBrief} />
        </aside>
      </div>
    </div>
  );
}
