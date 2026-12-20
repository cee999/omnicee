/**
 * How old a price is, judged from the server's tick time.
 * A price older than STALE_MS is shown as stale, never as live.
 */
export const FRESH_MS = 20_000;
export const STALE_MS = 90_000;

export function tickAgeMs(quote, now) {
  const t = Number(quote?.ts);
  if (!Number.isFinite(t) || t <= 0) return null;
  return Math.max(0, now - t);
}

export function freshnessOf(ageMs) {
  if (ageMs == null) return 'unknown';
  if (ageMs <= FRESH_MS) return 'fresh';
  if (ageMs <= STALE_MS) return 'aging';
  return 'stale';
}

export function formatAge(ageMs) {
  if (ageMs == null) return '';
  const s = Math.round(ageMs / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.round(m / 60);
  return h < 48 ? `${h}h` : `${Math.round(h / 24)}d`;
}
