import React, { useEffect, useMemo, useRef, useState } from 'react';
import useMediaQuery from '../lib/useMediaQuery.js';
import './scanner.css';
import './newsdesk.css';

const CATS = [['all', 'All'], ['crypto', 'Crypto'], ['forex', 'Forex'], ['commodity', 'Commodities'], ['macro', 'Macro']];
const safeUrl = (u) => (typeof u === 'string' && /^https?:\/\//i.test(u) ? u : null);
const ago = (ms, now) => {
  const m = Math.max(0, Math.round((now - ms) / 60000));
  return m < 1 ? 'just now' : m < 60 ? `${m}m ago` : m < 1440 ? `${Math.floor(m / 60)}h ago` : `${Math.floor(m / 1440)}d ago`;
};
const until = (ms, now) => {
  const s = Math.round((ms - now) / 1000);
  if (s <= 0) return Math.abs(s) < 1800 ? 'live now' : `${Math.round(-s / 3600)}h ago`;
  const m = Math.floor(s / 60);
  return m < 60 ? `in ${m}m` : m < 1440 ? `in ${Math.floor(m / 60)}h ${m % 60}m` : `in ${Math.floor(m / 1440)}d ${Math.floor((m % 1440) / 60)}h`;
};
const TONE = { positive: ['▲', 'sc-pos', 'positive wording'], negative: ['▼', 'sc-neg', 'negative wording'], neutral: ['◆', 'sc-dimtxt', 'neutral wording'] };

/** Polls the combined desk endpoint; keeps the last good payload when a poll fails. */
function useDesk(fetcher, everyMs = 30000) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [loadedAt, setLoadedAt] = useState(0);
  useEffect(() => {
    let dead = false;
    const go = async () => {
      try {
        const j = await fetcher('/api/news/desk?limit=120&hours=24', 25000);
        if (!dead) { setData(j); setErr(null); setLoadedAt(Date.now()); }
      } catch (e) { if (!dead && !e?.soft) setErr(String(e?.message || e)); }
    };
    go();
    const id = setInterval(go, everyMs);
    return () => { dead = true; clearInterval(id); };
  }, [fetcher, everyMs]);
  return { data, err, loadedAt };
}

function Story({ s, now, labelOf, onAsset }) {
  const [open, setOpen] = useState(false);
  const [glyph, toneCls, toneTxt] = TONE[s.tone.label] || TONE.neutral;
  const main = safeUrl(s.sources[0]?.url);
  const [badImage, setBadImage] = useState(false);
  const image = !badImage && /^https:\/\//i.test(s.image || '') ? s.image : null;
  return (
    <article className={`nd-story nd-i-${s.impact.level.toLowerCase()}`}>
      <div className="nd-tags">
        {s.breaking && <span className="nd-breaking">BREAKING</span>}
        <span className={`sc-pill ${s.impact.level === 'HIGH' ? 'sc-bad' : s.impact.level === 'MEDIUM' ? 'sc-warn' : 'sc-dim'}`}>{s.impact.level === 'MEDIUM' ? 'MED' : s.impact.level} impact</span>
        <span className="sc-pill sc-dim">{s.category}</span>
        <span className={`nd-tone ${toneCls}`} title={`Headline tone: ${toneTxt} (describes the words, not a price forecast)`}>{glyph}<small>tone</small></span>
        <small className="nd-age">{ago(s.publishedAt, now)}</small>
      </div>
      {image && <img className="nd-img" src={image} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" onError={() => setBadImage(true)} />}
      <h3>{main ? <a href={main} target="_blank" rel="noopener noreferrer">{s.headline}</a> : s.headline}</h3>
      {s.assets.length > 0 && (
        <div className="nd-assets" aria-label="Markets affected">
          {s.assets.map((a) => <button key={a} type="button" onClick={() => onAsset(a)}>{labelOf(a)}</button>)}
        </div>
      )}
      {s.summary && (
        <>
          <p className={`nd-summary${open ? ' is-open' : ''}`}>{s.summary}</p>
          {s.summary.length > 140 && <button type="button" className="nd-more" onClick={() => setOpen((v) => !v)} aria-expanded={open}>{open ? 'Less' : 'More'}</button>}
        </>
      )}
      <div className="nd-sources">
        {s.nSources > 1 && <b className="sc-pos">Confirmed by {s.nSources} outlets</b>}
        {s.sources.slice(0, 4).map((r) => {
          const u = safeUrl(r.url);
          return u ? <a key={r.id + r.url} href={u} target="_blank" rel="noopener noreferrer">{r.name}</a> : <span key={r.id + r.url}>{r.name}</span>;
        })}
      </div>
    </article>
  );
}

function Calendar({ events, now }) {
  return (
    <section className="nd-card" aria-label="Economic calendar">
      <header className="nd-cardhead"><b>Economic calendar</b><small className="sc-dimtxt">high & medium impact</small></header>
      {!events?.length ? <p className="sc-fine">No major releases in the next 72 hours.</p> : (
        <ul className="nd-cal">
          {events.slice(0, 12).map((e) => {
            const live = e.time <= now && now - e.time < 1800000;
            return (
              <li key={`${e.name}${e.time}${e.currency}`} className={live ? 'is-live' : ''}>
                <span className={`nd-impact nd-${e.impact}`} title={`${e.impact} impact`} />
                <span className="nd-calmain"><b>{e.currency}</b> {e.name}
                  <small>{[e.forecast != null && `forecast ${e.forecast}`, e.previous != null && `previous ${e.previous}`, e.actual != null && `actual ${e.actual}`].filter(Boolean).join(' · ') || 'no figures yet'}</small></span>
                <b className="nd-countdown">{until(e.time, now)}</b>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function CryptoPulse({ crypto }) {
  const fg = crypto?.fearGreed;
  const g = crypto?.global;
  if (!fg && !g) return null;
  return (
    <section className="nd-card" aria-label="Crypto pulse">
      <header className="nd-cardhead"><b>Crypto pulse</b></header>
      {fg && (
        <div className="nd-fg">
          <div className="nd-fghead"><span>Fear &amp; Greed</span><b>{fg.value} · {fg.label}</b></div>
          <span className="nd-fgbar" role="img" aria-label={`Fear and greed index ${fg.value} of 100`}><i style={{ left: `${Math.min(98, Math.max(2, fg.value))}%` }} /></span>
          <div className="nd-fgscale"><small>Extreme fear</small><small>Extreme greed</small></div>
        </div>
      )}
      {g && (
        <div className="nd-kpis">
          <div><small>BTC dominance</small><b>{g.btcDominance != null ? `${g.btcDominance.toFixed(1)}%` : '—'}</b></div>
          <div><small>Total market cap</small><b>{g.totalMarketCapUsd ? `$${(g.totalMarketCapUsd / 1e12).toFixed(2)}T` : '—'}</b></div>
          <div><small>24h change</small><b className={g.marketCapChange24h >= 0 ? 'sc-pos' : 'sc-neg'}>{g.marketCapChange24h != null ? `${g.marketCapChange24h > 0 ? '+' : ''}${g.marketCapChange24h.toFixed(2)}%` : '—'}</b></div>
        </div>
      )}
    </section>
  );
}

function Sources({ status, now }) {
  const rows = Object.entries(status?.sources || {});
  return (
    <section className="nd-card" aria-label="Source health">
      <header className="nd-cardhead"><b>Sources</b><span className={`sc-pill ${status?.live ? 'sc-good' : 'sc-bad'}`}>{status?.live ?? 0} of {status?.total ?? 0} live</span></header>
      <ul className="nd-src">
        {rows.map(([id, h]) => (
          <li key={id}>
            <span className={`nd-dot ${h.ok ? 'ok' : h.ok === false ? 'bad' : ''}`} aria-hidden="true" />
            <b>{h.name}</b>
            <small>{h.ok ? `${h.items} items · ${ago(h.lastOk, now)}` : h.lastError || 'waiting'}</small>
          </li>
        ))}
      </ul>
      <p className="sc-fine">Sources are polled independently; one failing never affects the rest. Headlines that several outlets report are merged into one story.</p>
    </section>
  );
}

export default function NewsDesk({ fetcher, labelOf = (s) => s, now }) {
  const wide = useMediaQuery('(min-width: 1100px)');
  const { data, err, loadedAt } = useDesk(fetcher);
  const [cat, setCat] = useState('all');
  const [asset, setAsset] = useState(null);
  const [minImpact, setMinImpact] = useState('ALL');
  const [sort, setSort] = useState('rank');
  const [q, setQ] = useState('');
  const [view, setView] = useState('stream');
  const [toast, setToast] = useState(null);
  const seenBreaking = useRef(null);
  const t = now || Date.now();

  // vibrate + toast for a breaking story that appears AFTER the first load
  useEffect(() => {
    if (!data?.breaking) return;
    const ids = new Set(data.breaking.map((b) => b.id));
    if (seenBreaking.current) {
      const fresh = data.breaking.find((b) => !seenBreaking.current.has(b.id));
      if (fresh) { setToast(fresh); try { navigator.vibrate?.([80, 40, 80]); } catch (_) { /* unsupported */ } }
    }
    seenBreaking.current = ids;
  }, [data]);
  useEffect(() => { if (!toast) return undefined; const id = setTimeout(() => setToast(null), 9000); return () => clearTimeout(id); }, [toast]);

  const stories = useMemo(() => {
    let rows = data?.stories || [];
    if (cat !== 'all') rows = rows.filter((s) => s.category === cat);
    if (asset) rows = rows.filter((s) => s.assets.includes(asset));
    if (minImpact === 'HIGH') rows = rows.filter((s) => s.impact.level === 'HIGH');
    if (minImpact === 'MEDIUM') rows = rows.filter((s) => s.impact.level !== 'LOW');
    if (q.trim()) rows = rows.filter((s) => s.headline.toLowerCase().includes(q.trim().toLowerCase()));
    return [...rows].sort(sort === 'latest' ? (a, b) => b.publishedAt - a.publishedAt : (a, b) => b.rank - a.rank);
  }, [data, cat, asset, minImpact, sort, q]);
  const counts = useMemo(() => {
    const c = { all: (data?.stories || []).length };
    (data?.stories || []).forEach((s) => { c[s.category] = (c[s.category] || 0) + 1; });
    return c;
  }, [data]);
  const mood = data?.pulse?.market;
  const stale = loadedAt && Date.now() - loadedAt > 120000;

  const stream = (
    <section className="nd-panel" aria-label="News stream">
      {data?.pulse && (
        <div className="nd-pulse" role="list" aria-label="News pulse by market (last 6 hours)">
          {Object.entries(data.pulse.assets).filter(([, v]) => v.n > 0).sort((a, b) => b[1].n - a[1].n).map(([a, v]) => (
            <button key={a} type="button" role="listitem" className={asset === a ? 'on' : ''} onClick={() => setAsset(asset === a ? null : a)}>
              <b>{labelOf(a)}</b>
              <span className={v.label === 'positive' ? 'sc-pos' : v.label === 'negative' ? 'sc-neg' : 'sc-dimtxt'}>{v.label === 'positive' ? '▲' : v.label === 'negative' ? '▼' : '◆'} {v.n}</span>
              {v.high > 0 && <i className="nd-hi" title={`${v.high} high-impact`} />}
            </button>
          ))}
        </div>
      )}
      <div className="nd-filters">
        <div className="sc-chips" role="tablist" aria-label="Category">
          {CATS.map(([k, l]) => <button key={k} type="button" role="tab" aria-selected={cat === k} className={cat === k ? 'on' : ''} onClick={() => setCat(k)}>{l}{counts[k] ? ` ${counts[k]}` : ''}</button>)}
        </div>
        <div className="sc-bar">
          <div className="sc-seg" role="group" aria-label="Impact">
            {[['ALL', 'All'], ['MEDIUM', 'Med+'], ['HIGH', 'High']].map(([k, l]) => <button key={k} type="button" aria-pressed={minImpact === k} className={minImpact === k ? 'on' : ''} onClick={() => setMinImpact(k)}>{l}</button>)}
          </div>
          <div className="sc-seg" role="group" aria-label="Sort">
            {[['rank', 'Top'], ['latest', 'Latest']].map(([k, l]) => <button key={k} type="button" aria-pressed={sort === k} className={sort === k ? 'on' : ''} onClick={() => setSort(k)}>{l}</button>)}
          </div>
          <input className="nd-search" type="search" inputMode="search" placeholder="Search headlines" aria-label="Search headlines" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        {asset && <button type="button" className="nd-clear" onClick={() => setAsset(null)}>Showing {labelOf(asset)} only — tap to clear</button>}
      </div>
      {!data && !err && <div className="sc-empty">Loading the news desk…</div>}
      {data && stories.length === 0 && <div className="sc-empty">{(data.stories || []).length === 0 ? 'No stories yet. The desk is polling its sources and will fill in within a minute.' : 'No stories match these filters.'}</div>}
      <div className="nd-list">{stories.map((s) => <Story key={s.id} s={s} now={t} labelOf={labelOf} onAsset={setAsset} />)}</div>
    </section>
  );
  const side = (<><Calendar events={data?.calendar} now={t} /><CryptoPulse crypto={data?.crypto} /><Sources status={data?.status} now={t} /></>);

  return (
    <div className="nd">
      <header className="sc-head">
        <div>
          <h1><span className={`sc-live${stale ? ' is-stale' : ''}`} aria-hidden="true" />News desk</h1>
          <p>
            {data ? <>{data.count} stories from {data.status?.live ?? 0} live sources{mood ? <> · market wording <b className={mood.label === 'positive' ? 'sc-pos' : mood.label === 'negative' ? 'sc-neg' : ''}>{mood.label}</b></> : null}{stale ? ' · data is stale, reconnecting' : ''}</> : 'Connecting to sources…'}
          </p>
        </div>
      </header>
      {err && <div className="sc-banner" role="alert">News unavailable: {err}</div>}
      {data && data.enabled === false && <div className="sc-banner">The news desk is switched off on the server.</div>}
      {data?.breaking?.length > 0 && (
        <div className="nd-banner" role="region" aria-label="Breaking news">
          <span className="nd-breaking">BREAKING</span>
          <ul>{data.breaking.slice(0, 3).map((b) => <li key={b.id}><a href={safeUrl(b.sources[0]?.url) || undefined} target="_blank" rel="noopener noreferrer">{b.headline}</a><small>{ago(b.publishedAt, t)}</small></li>)}</ul>
        </div>
      )}
      {wide ? (
        <div className="nd-wide">
          <div className="nd-main">{stream}</div>
          <aside className="nd-side" aria-label="Calendar and context">{side}</aside>
        </div>
      ) : (
        <div className="nd-narrow">
          <div className="sc-views nd-views" role="tablist" aria-label="News views">
            {[['stream', 'Stream'], ['context', 'Calendar']].map(([k, l]) => <button key={k} type="button" role="tab" aria-selected={view === k} className={view === k ? 'on' : ''} onClick={() => setView(k)}>{l}</button>)}
          </div>
          {view === 'stream' ? stream : <div className="nd-panel">{side}</div>}
        </div>
      )}
      {toast && (
        <div className="sc-toast" role="status" aria-live="polite">
          <button type="button" onClick={() => { setView('stream'); setToast(null); }}>
            <span className="sc-grade sc-gA">!</span><span><b>Breaking: {toast.headline.slice(0, 90)}</b><small>{toast.sources[0]?.name} — tap to view</small></span>
          </button>
          <button type="button" className="sc-x" onClick={() => setToast(null)} aria-label="Dismiss">×</button>
        </div>
      )}
    </div>
  );
}
