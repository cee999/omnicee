import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import './news.css';

export const MARKET_LABEL = {
  XAUUSD: 'Gold', BTCUSDT: 'Bitcoin', ETHUSDT: 'Ethereum', USOIL: 'Oil',
  EURUSD: 'EUR/USD', GBPUSD: 'GBP/USD', USDJPY: 'USD/JPY', UUP: 'Dollar',
};
const SCOPES = [
  { id: 'all', label: 'All' },
  { id: 'forex', label: 'Forex' },
  { id: 'crypto', label: 'Crypto' },
  { id: 'commodity', label: 'Gold & Oil' },
  { id: 'macro', label: 'Central banks' },
];
const FX = ['EURUSD', 'GBPUSD', 'USDJPY', 'UUP'];
const CRYPTO = ['BTCUSDT', 'ETHUSDT'];
const COMMODITY = ['XAUUSD', 'USOIL'];
const PAGE = 40;

const safeUrl = (u) => (/^https?:\/\//i.test(u || '') ? u : null);
export const inScope = (n, scope) => {
  if (scope === 'all') return true;
  const m = n.markets || [];
  if (scope === 'forex') return n.category === 'forex' || m.some((s) => FX.includes(s));
  if (scope === 'crypto') return n.category === 'crypto' || m.some((s) => CRYPTO.includes(s));
  if (scope === 'commodity') return n.category === 'commodity' || m.some((s) => COMMODITY.includes(s));
  return n.category === 'macro';
};

export function ago(ms, now) {
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 45) return 'just now';
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

/** Headlines about one market in the recent past, for the scanner's event-risk chip. */
export function newsRisk(items, symbol, now, windowMs = 3 * 3600_000) {
  const hits = (items || []).filter((n) => (n.markets || []).includes(symbol) && now - n.datetime <= windowMs);
  const high = hits.filter((n) => n.impact === 'high');
  const tone = hits.reduce((a, n) => a + (n.tone === 'positive' ? 1 : n.tone === 'negative' ? -1 : 0), 0);
  return { total: hits.length, high: high.length, tone, latest: high[0] || hits[0] || null };
}

/**
 * Polls the news wire. Pauses while the tab is hidden, refreshes the moment it is shown again,
 * and remembers which headlines are new since the last poll so the UI can flag them.
 */
export function useNewsWire(fetcher, { enabled = true, everyMs = 60_000 } = {}) {
  const [state, setState] = useState({ items: [], meta: null, loading: true, error: null, fresh: {} });
  const seen = useRef(null);
  const load = useCallback(async () => {
    try {
      const r = await fetcher('/api/news?limit=100');
      if (!r || r.ok === false) throw new Error('news unavailable');
      const items = Array.isArray(r.news) ? r.news : [];
      setState((prev) => {
        const known = seen.current;
        const fresh = { ...prev.fresh };
        const t = Date.now();
        if (known) for (const n of items) if (n.id && !known.has(n.id)) fresh[n.id] = t;
        for (const k of Object.keys(fresh)) if (t - fresh[k] > 90_000) delete fresh[k];
        seen.current = new Set(items.map((n) => n.id).filter(Boolean));
        return {
          items, loading: false, error: null, fresh,
          meta: { asOf: r.asOf || t, live: r.liveSources ?? null, total: r.totalSources ?? null, stale: !!r.stale },
        };
      });
    } catch (e) {
      setState((prev) => ({ ...prev, loading: false, error: e?.message || 'News request failed' }));
    }
  }, [fetcher]);
  useEffect(() => {
    if (!enabled) return undefined;
    load();
    const iv = setInterval(() => { if (!document.hidden) load(); }, everyMs);
    const vis = () => { if (!document.hidden) load(); };
    document.addEventListener('visibilitychange', vis);
    return () => { clearInterval(iv); document.removeEventListener('visibilitychange', vis); };
  }, [enabled, everyMs, load]);
  return { ...state, refresh: load };
}

function Chip({ tone, children }) {
  return <span className={`nw-chip nw-${tone}`}>{children}</span>;
}

function Pulse({ items, now, market, onPick }) {
  const rows = useMemo(() => Object.keys(MARKET_LABEL).map((sym) => {
    const r = newsRisk(items, sym, now, 6 * 3600_000);
    return { sym, ...r };
  }).filter((r) => r.total > 0).sort((a, b) => b.high - a.high || b.total - a.total), [items, now]);
  if (!rows.length) return null;
  return (
    <div className="nw-pulse" role="group" aria-label="Headlines per market in the last 6 hours">
      {rows.map((r) => (
        <button key={r.sym} type="button" className={`nw-pm${market === r.sym ? ' on' : ''}`} aria-pressed={market === r.sym}
          onClick={() => onPick(market === r.sym ? null : r.sym)}>
          <b>{MARKET_LABEL[r.sym]}</b>
          <span>{r.total} <small>6h</small>{r.high > 0 && <em> · {r.high} high</em>}</span>
          <i className={r.tone > 0 ? 'up' : r.tone < 0 ? 'down' : ''}>{r.tone > 0 ? '▲ positive' : r.tone < 0 ? '▼ negative' : '◆ mixed'}</i>
        </button>
      ))}
    </div>
  );
}

function Story({ n, now, open, onToggle, isNew }) {
  const url = safeUrl(n.url);
  return (
    <article className={`nw-item${isNew ? ' nw-new' : ''}${n.impact === 'high' ? ' nw-hi' : ''}`}>
      <button type="button" className="nw-head" aria-expanded={open} onClick={onToggle}>
        <span className="nw-meta">
          <b>{n.source || 'News'}</b><span>{ago(n.datetime, now)}</span>
          {isNew && <Chip tone="new">NEW</Chip>}
        </span>
        <span className="nw-title">{n.headline}</span>
        <span className="nw-tags">
          {n.impact === 'high' && <Chip tone="high">High impact</Chip>}
          {n.impact === 'medium' && <Chip tone="med">Medium</Chip>}
          {n.tone === 'positive' && <Chip tone="up">▲ positive tone</Chip>}
          {n.tone === 'negative' && <Chip tone="down">▼ negative tone</Chip>}
          {(n.markets || []).slice(0, 3).map((m) => <Chip key={m} tone="mkt">{MARKET_LABEL[m] || m}</Chip>)}
        </span>
      </button>
      {open && (
        <div className="nw-body">
          {n.summary ? <p>{n.summary}</p> : <p className="nw-dim">The source gave no summary.</p>}
          {url && <a href={url} target="_blank" rel="noopener noreferrer">Read at {n.source || 'source'} ↗</a>}
        </div>
      )}
    </article>
  );
}

export default function NewsTab({ wire, now }) {
  const { items, meta, loading, error, fresh, refresh } = wire;
  const [scope, setScope] = useState('all');
  const [market, setMarket] = useState(null);
  const [impactOnly, setImpactOnly] = useState(false);
  const [sort, setSort] = useState('latest');
  const [openId, setOpenId] = useState(null);
  const [limit, setLimit] = useState(PAGE);

  const list = useMemo(() => {
    let out = items.filter((n) => inScope(n, scope));
    if (market) out = out.filter((n) => (n.markets || []).includes(market));
    if (impactOnly) out = out.filter((n) => n.impact === 'high');
    if (sort === 'top') out = [...out].sort((a, b) => (b.score - a.score) || (b.datetime - a.datetime));
    return out;
  }, [items, scope, market, impactOnly, sort]);

  const breaking = useMemo(
    () => items.filter((n) => n.impact === 'high' && now - n.datetime < 60 * 60_000).slice(0, 4),
    [items, now],
  );

  const updated = meta?.asOf ? ago(meta.asOf, now) : null;
  const noSources = meta && meta.total > 0 && meta.live === 0;

  return (
    <div className="nw">
      <header className="nw-top">
        <div>
          <h2>Market wire</h2>
          <p className="nw-sub">
            <span className={`nw-live${error || noSources ? ' off' : ''}`} aria-hidden="true" />
            {error ? 'Connection problem' : noSources ? 'No sources reachable' : 'Live'}
            {meta?.live != null && !error ? ` · ${meta.live}/${meta.total} sources` : ''}
            {updated && !error ? ` · updated ${updated === 'just now' ? 'just now' : `${updated} ago`}` : ''}
            {meta?.stale ? ' · showing last good copy' : ''}
          </p>
        </div>
        <button type="button" className="nw-refresh" onClick={refresh} aria-label="Refresh news">↻</button>
      </header>

      {breaking.length > 0 && (
        <section aria-label="Breaking" className="nw-break">
          <h3>Breaking · last hour</h3>
          <div className="nw-snap">
            {breaking.map((n) => (
              <button key={n.id} type="button" className="nw-bcard" onClick={() => { setScope('all'); setMarket(null); setOpenId(n.id); }}>
                <small>{n.source} · {ago(n.datetime, now)}</small>
                <span>{n.headline}</span>
              </button>
            ))}
          </div>
        </section>
      )}

      <Pulse items={items} now={now} market={market} onPick={setMarket} />

      <div className="nw-filters" role="toolbar" aria-label="News filters">
        <div className="nw-scopes">
          {SCOPES.map((s) => (
            <button key={s.id} type="button" aria-pressed={scope === s.id} onClick={() => setScope(s.id)}>{s.label}</button>
          ))}
        </div>
        <div className="nw-opts">
          <button type="button" aria-pressed={impactOnly} onClick={() => setImpactOnly((v) => !v)}>High impact only</button>
          <button type="button" aria-pressed={sort === 'top'} onClick={() => setSort((v) => (v === 'top' ? 'latest' : 'top'))}>{sort === 'top' ? 'Top stories' : 'Newest first'}</button>
        </div>
      </div>

      {loading && !items.length ? (
        <div className="nw-skel" role="status">{[0, 1, 2, 3].map((i) => <div key={i} />)}<span className="nw-sr">Loading headlines</span></div>
      ) : error && !items.length ? (
        <div className="nw-empty" role="alert"><b>Could not load the news</b><p>{error}</p><button type="button" onClick={refresh}>Try again</button></div>
      ) : !list.length ? (
        <div className="nw-empty">
          <b>{items.length ? 'Nothing matches these filters' : noSources ? 'The server cannot reach any news source' : 'No headlines yet'}</b>
          <p>{items.length ? 'Clear a filter to see more.' : 'It retries every minute on its own.'}</p>
          {items.length > 0 && <button type="button" onClick={() => { setScope('all'); setMarket(null); setImpactOnly(false); }}>Clear filters</button>}
        </div>
      ) : (
        <>
          <div className="nw-list">
            {list.slice(0, limit).map((n) => (
              <Story key={n.id || n.url} n={n} now={now} open={openId === n.id}
                onToggle={() => setOpenId(openId === n.id ? null : n.id)} isNew={!!fresh[n.id]} />
            ))}
          </div>
          {list.length > limit && <button type="button" className="nw-more" onClick={() => setLimit((l) => l + PAGE)}>Show {Math.min(PAGE, list.length - limit)} more</button>}
        </>
      )}
      <p className="nw-foot">Headlines come from trade press, central banks and news searches. Tone is a word count of the headline, not a forecast.</p>
    </div>
  );
}
