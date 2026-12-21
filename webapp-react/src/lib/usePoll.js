import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * Polls one endpoint through the app's authenticated fetcher.
 * Pauses while the page is hidden, refreshes when it becomes visible, never lets a slow
 * response overwrite a newer one, and keeps the last good data on screen if a refresh fails.
 */
export function usePoll(fetcher, path, { everyMs = 30_000, enabled = true } = {}) {
  const [state, setState] = useState({ data: null, error: null, loading: true, at: 0 });
  const seq = useRef(0);
  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const data = await fetcher(path, 20_000);
      if (mine !== seq.current) return;
      setState({ data, error: null, loading: false, at: Date.now() });
    } catch (e) {
      if (mine !== seq.current || e?.soft) return;
      setState((prev) => ({ ...prev, loading: false, error: String(e?.message || e) }));
    }
  }, [fetcher, path]);
  useEffect(() => {
    if (!enabled) return undefined;
    load();
    const iv = setInterval(() => { if (!document.hidden) load(); }, everyMs);
    const vis = () => { if (!document.hidden) load(); };
    document.addEventListener('visibilitychange', vis);
    return () => { seq.current += 1; clearInterval(iv); document.removeEventListener('visibilitychange', vis); };
  }, [enabled, everyMs, load]);
  return { ...state, refresh: load };
}
