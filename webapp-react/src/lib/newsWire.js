import { useCallback, useEffect, useRef, useState } from 'react';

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
