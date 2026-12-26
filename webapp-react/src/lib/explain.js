// Turns the engine's terse audit entries into what a trader needs to read.
// Pure functions only (no React, no DOM) so they are unit-tested with `npm test`.

export const DEFAULT_THRESHOLD = 75;

const AGENT_LABEL = {
  smc: 'Smart-money',
  mtf: 'Multi-timeframe',
  momentum: 'Momentum',
  pattern: 'Pattern',
  fractal: 'Fractal',
  microstructure: 'Microstructure',
  sentiment: 'Sentiment',
  volume_oi: 'Volume and open interest',
};

export function agentLabel(name) {
  const key = String(name || '').toLowerCase();
  return AGENT_LABEL[key] || (key ? key.charAt(0).toUpperCase() + key.slice(1) : 'An');
}

const num = (v) => Number(v);
const trim = (n) => (Number.isInteger(n) ? String(n) : n.toFixed(1).replace(/\.0$/, ''));

// tone: gap (score short of the line), agent (agents disagree), risk (a risk
// rule stopped it), setup (needs configuration, applies to every market),
// info (context), ok (supporting evidence).
const RULES = [
  [/^score (\d+(?:\.\d+)?) < (\d+(?:\.\d+)?)$/i, (m) => ({ text: `Score ${trim(num(m[1]))}, needs ${trim(num(m[2]))}`, tone: 'gap', score: num(m[1]), threshold: num(m[2]) })],
  [/^score below (\d+)/i, (m) => ({ text: `Score is below ${m[1]}`, tone: 'gap', threshold: num(m[1]) })],
  [/^core agent (\w+) opposes$/i, (m) => ({ text: `${agentLabel(m[1])} agent disagrees with the setup`, tone: 'agent' })],
  [/^agent consensus ([\d.]+) < ([\d.]+)$/i, (m) => ({ text: `Agents agree ${m[1]}, needs ${m[2]}`, tone: 'agent' })],
  [/^weak swarm consensus$/i, () => ({ text: 'The agents are split on direction', tone: 'agent' })],
  [/^ensemble score < (\d+)/i, (m) => ({ text: `Combined agent score is below ${m[1]}`, tone: 'agent' })],
  [/^ensemble gate rejected$/i, () => ({ text: 'The agent ensemble rejected the setup', tone: 'agent' })],
  [/^account balance unknown/i, () => ({ text: 'Account balance has not synced from MT5, so trades cannot be sized', tone: 'setup' })],
  [/^no risk\/reward/i, () => ({ text: 'No clean stop and target yet', tone: 'risk' })],
  [/^risk evaluation rejected$/i, () => ({ text: 'The risk check rejected this trade', tone: 'risk' })],
  [/^rr ([\d.]+) < ([\d.]+)$/i, (m) => ({ text: `Reward-to-risk is ${m[1]}, needs ${m[2]}`, tone: 'risk' })],
  [/^effective risk ([\d.]+)% > ([\d.]+)%$/i, (m) => ({ text: `Position risk ${m[1]}% is above the ${m[2]}% limit`, tone: 'risk' })],
  [/^consecutive loss halt/i, () => ({ text: 'Paused after a run of consecutive losses', tone: 'risk' })],
  [/^consecutive losses/i, () => ({ text: 'Recent losses are limiting new trades', tone: 'risk' })],
  [/^daily trade cap/i, () => ({ text: 'Daily trade limit reached', tone: 'risk' })],
  [/^overtrading this hour/i, () => ({ text: 'Too many trades this hour', tone: 'risk' })],
  [/^symbol loss streak/i, () => ({ text: 'Cooling off after recent losses on this market', tone: 'risk' })],
  [/^adaptive learning blocks/i, () => ({ text: 'Past results on this setup block it', tone: 'risk' })],
  [/^market structure is chop$/i, () => ({ text: 'Price is choppy with no clear structure', tone: 'info' })],
  [/^dxy diverges$/i, () => ({ text: 'The dollar index points the other way', tone: 'info' })],
  [/^dxy confirms$/i, () => ({ text: 'The dollar index agrees', tone: 'ok' })],
  [/blocked, but no reason was recorded/i, () => ({ text: 'Blocked with no reason recorded. This is a bug worth reporting', tone: 'setup' })],
];

export function explainFailure(raw) {
  const text = String(raw ?? '').trim();
  for (const [re, make] of RULES) {
    const m = text.match(re);
    if (m) return { ...make(m), raw: text };
  }
  // Unknown reason: show it rather than hide it.
  return { text: text ? text.charAt(0).toUpperCase() + text.slice(1) : 'Unknown reason', tone: 'info', raw: text };
}

// A market within this many points of its bar is "getting close". Scores run 50 (no
// conviction) to 100, so this is a fixed distance and not a share of the bar.
export const NEAR_GAP = 10;

export function isClose(score, needed) {
  return Number.isFinite(score) && Number.isFinite(needed) && score < needed && needed - score <= NEAR_GAP;
}

export function leanOf(value) {
  const v = String(value || '').toUpperCase();
  if (v === 'BUY' || v === 'LONG') return 'BUY';
  if (v === 'SELL' || v === 'SHORT') return 'SELL';
  return v === 'NEUTRAL' ? 'NEUTRAL' : null;
}

export const LEAN_TEXT = { BUY: '▲ Leaning buy', SELL: '▼ Leaning sell', NEUTRAL: '◆ No lean' };

function liveSignalFor(signals, symbol) {
  const list = Array.isArray(signals) ? signals : [];
  return list.find((s) => s && s.symbol === symbol && leanOf(s.action || s.direction) && leanOf(s.action || s.direction) !== 'NEUTRAL' &&
    s.open !== false && !s.outcome && !/closed|expired|stopped|hit/i.test(String(s.status || ''))) || null;
}

/**
 * One row per tracked market, from the engine's latest verdict for it.
 * verdict: signal | live | blocked | near | waiting | error | pending
 * A stored signal only stands in while the engine has no verdict yet (just restarted).
 */
export function buildLedger({ symbols, labelOf = (s) => s, verdicts = {}, signals, quotes = {}, prices = {}, changes = {} }) {
  return symbols.map((symbol) => {
    const v = verdicts?.[symbol] || null;
    const q = quotes[symbol] || {};
    const bid = q.bid ?? q.price ?? prices[symbol] ?? null;
    const ask = q.ask ?? q.price ?? prices[symbol] ?? null;
    const reasons = (v?.missing || []).map(explainFailure);
    const threshold = v?.scoreNeeded ?? DEFAULT_THRESHOLD;
    const score = v?.score != null && Number.isFinite(Number(v.score)) ? Number(v.score) : null;
    const sig = v ? null : liveSignalFor(signals, symbol);
    let verdict = 'pending';
    const closed = v?.status === 'CLOSED';
    if (v?.status === 'SIGNAL' || sig) verdict = 'signal';
    else if (v?.status === 'LIVE') verdict = 'live';
    else if (closed) verdict = 'closed';
    else if (v?.status === 'ERROR') verdict = 'error';
    else if (v?.status === 'WAIT') {
      if (score != null && score >= threshold) verdict = 'blocked';
      else verdict = isClose(score, threshold) ? 'near' : 'waiting';
    }
    const analysed = verdict !== 'pending' && verdict !== 'error' && !closed;
    const lean = analysed ? leanOf(v ? v.lean : sig.action || sig.direction) : null;
    return {
      symbol, label: labelOf(symbol), verdict, score, threshold, lean,
      side: lean === 'BUY' || lean === 'SELL' ? lean : null,
      reasons, bid, ask, change: changes[symbol] ?? null, source: q.source || null, at: v?.at ?? null,
    };
  });
}

// Reasons that apply to the whole system (shown once, not on every row).
export function setupIssues(rows) {
  const seen = new Map();
  for (const r of rows) for (const x of r.reasons) if (x.tone === 'setup' && !seen.has(x.text)) seen.set(x.text, x);
  return [...seen.values()];
}

// The one or two sentences a trader reads first, per row.
export function rowSummary(row) {
  const own = row.reasons.filter((r) => r.tone !== 'setup' && r.tone !== 'ok');
  if (row.verdict === 'pending') return own[0] ? `Not analysed: ${own[0].text}.` : 'Not analysed yet.';
  if (row.verdict === 'closed') return 'Market closed. No buy or sell lean until it reopens.';
  if (row.verdict === 'error') return 'Analysis failed this cycle. This is a fault, not a wait.';
  if (row.verdict === 'signal') return row.side ? `${row.side === 'BUY' ? 'Buy' : 'Sell'} setup cleared every check.` : 'Cleared every check.';
  if (row.verdict === 'live') return 'A signal for this market is already live.';
  const parts = [];
  if ((row.verdict === 'waiting' || row.verdict === 'near') && row.score != null) {
    const need = Math.max(0, Math.round((row.threshold - row.score) * 10) / 10);
    parts.push(`${row.verdict === 'near' ? 'Only' : 'Needs'} ${trim(need)} more points to qualify.`);
  }
  const first = own.find((r) => r.tone !== 'gap');
  if (first) parts.push(`${first.text}.`);
  else if (!parts.length && own[0]) parts.push(`${own[0].text}.`);
  return parts.join(' ') || 'No qualifying setup.';
}

export function headline(rows) {
  const live = rows.filter((r) => r.verdict === 'signal');
  const analysed = rows.filter((r) => !['pending', 'error', 'closed'].includes(r.verdict));
  if (!analysed.length && !live.length && rows.some((r) => r.verdict === 'closed')) return 'Markets are closed.';
  if (!analysed.length && !live.length) return 'The engine is warming up. Verdicts appear after the first analysis cycle.';
  if (live.length) {
    const names = live.map((r) => `${r.label}${r.side ? ` ${r.side.toLowerCase()}` : ''}`).join(', ');
    return live.length === 1 ? `One signal is live: ${names}.` : `${live.length} signals are live: ${names}.`;
  }
  const scored = analysed.filter((r) => r.score != null).sort((a, b) => (b.score / b.threshold) - (a.score / a.threshold));
  const best = scored[0];
  if (!best) return 'Nothing qualifies right now.';
  if (best.verdict === 'blocked') return `${best.label} scores high enough but is held back by a rule.`;
  return `Nothing qualifies right now. ${best.label} is closest at ${trim(best.score)} of ${trim(best.threshold)}.`;
}

export function ago(ms, now = Date.now()) {
  if (!Number.isFinite(Number(ms)) || !ms) return null;
  const s = Math.max(0, Math.round((now - Number(ms)) / 1000));
  if (s < 5) return 'just now';
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
}
