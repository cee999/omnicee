/**
 * Reload the app by itself after a deploy. No banner: it waits for a moment that will not
 * interrupt anyone (app in the background, just reopened, or untouched and not being typed in).
 */
const ENTRY = /\/assets\/index-[\w-]+\.js/;
const IDLE_MS = 30_000;
const CHECK_MS = 2 * 60_000;

export function startAutoUpdate({ doc = document, fetcher = (...a) => fetch(...a), reload = () => window.location.reload(), store = window.sessionStorage } = {}) {
  const current = [...doc.scripts].map((s) => s.src.match(ENTRY)?.[0]).find(Boolean);
  if (!current) return () => {};          // dev server: nothing to compare
  let next = null;
  let touched = Date.now();

  const apply = (returning) => {
    if (!next) return;
    const typing = doc.activeElement?.matches?.('input, textarea, select');
    if (doc.visibilityState !== 'hidden' && (typing || (!returning && Date.now() - touched < IDLE_MS))) return;
    try {
      if (store.getItem('omnicee_updated_to') === next) return;   // never loop on one version
      store.setItem('omnicee_updated_to', next);
    } catch { return; }
    reload();
  };
  const check = async (returning = false) => {
    try {
      const res = await fetcher('/', { cache: 'no-store' });
      const found = res.ok && (await res.text()).match(ENTRY)?.[0];
      if (found && found !== current) next = found;
    } catch { /* offline or waking: try again later */ }
    apply(returning);
  };
  const onTouch = () => { touched = Date.now(); };
  const onVisibility = () => (doc.visibilityState === 'visible' ? check(true) : apply(false));
  const events = ['pointerdown', 'keydown', 'scroll'];
  events.forEach((e) => doc.addEventListener(e, onTouch, { capture: true, passive: true }));
  doc.addEventListener('visibilitychange', onVisibility);
  const timers = [setInterval(check, CHECK_MS), setInterval(() => apply(false), 10_000)];
  return () => {
    timers.forEach(clearInterval);
    events.forEach((e) => doc.removeEventListener(e, onTouch, { capture: true }));
    doc.removeEventListener('visibilitychange', onVisibility);
  };
}
