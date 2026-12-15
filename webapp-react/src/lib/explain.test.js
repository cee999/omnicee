import test from 'node:test';
import assert from 'node:assert/strict';
import { explainFailure, buildLedger, headline, rowSummary, setupIssues, latestBySymbol, ago } from './explain.js';

const SYMS = ['XAUUSD', 'BTCUSDT', 'EURUSD'];
const label = (s) => ({ XAUUSD: 'Gold', BTCUSDT: 'BTC' }[s] || s);

test('translates the engine strings a trader will actually see', () => {
  assert.equal(explainFailure('score 42 < 75').text, 'Score 42, needs 75');
  assert.equal(explainFailure('score 42 < 75').threshold, 75);
  assert.equal(explainFailure('core agent smc opposes').text, 'Smart-money agent disagrees with the setup');
  assert.equal(explainFailure('no risk/reward: no usable stop and target').text, 'No clean stop and target yet');
  assert.equal(explainFailure('account balance unknown — set ACCOUNT_BALANCE or sync the EA').tone, 'setup');
  assert.equal(explainFailure('rr 1.20 < 2').text, 'Reward-to-risk is 1.20, needs 2');
});

test('never hides a reason it does not recognise', () => {
  const r = explainFailure('some brand new gate fired');
  assert.equal(r.text, 'Some brand new gate fired');
  assert.equal(explainFailure('').text, 'Unknown reason');
});

test('ledger: waiting vs blocked vs pending is decided by the score against that market threshold', () => {
  const audit = [
    { kind: 'wait', symbol: 'XAUUSD', score: 51, failures: ['score 51 < 52'], at: 3 },
    { kind: 'wait', symbol: 'BTCUSDT', score: 80, failures: ['risk evaluation rejected'], at: 2 },
  ];
  const rows = buildLedger({ symbols: SYMS, labelOf: label, auditLog: audit, signals: [] });
  const by = Object.fromEntries(rows.map((r) => [r.symbol, r]));
  assert.equal(by.XAUUSD.verdict, 'waiting');
  assert.equal(by.XAUUSD.threshold, 52);            // gold's lower bar is read from the engine, not assumed
  assert.equal(by.BTCUSDT.verdict, 'blocked');      // score clears 75 but a rule stopped it
  assert.equal(by.EURUSD.verdict, 'pending');
});

test('ledger keeps only the newest audit entry per market', () => {
  const audit = [
    { kind: 'wait', symbol: 'XAUUSD', score: 10, failures: [], at: 1 },
    { kind: 'wait', symbol: 'XAUUSD', score: 60, failures: [], at: 9 },
  ];
  assert.equal(latestBySymbol(audit).XAUUSD.score, 60);
});

test('a live signal wins, and a closed one does not', () => {
  const audit = [{ kind: 'wait', symbol: 'EURUSD', score: 30, failures: ['score 30 < 75'], at: 1 }];
  const live = buildLedger({ symbols: ['EURUSD'], auditLog: audit, signals: [{ symbol: 'EURUSD', action: 'BUY' }] })[0];
  assert.equal(live.verdict, 'signal');
  assert.equal(live.side, 'BUY');
  const closed = buildLedger({ symbols: ['EURUSD'], auditLog: audit, signals: [{ symbol: 'EURUSD', action: 'BUY', status: 'closed' }] })[0];
  assert.equal(closed.verdict, 'waiting');
});

test('account-setup problems are reported once, not on every row', () => {
  const f = ['score 40 < 75', 'account balance unknown — set ACCOUNT_BALANCE or sync the EA'];
  const rows = buildLedger({ symbols: SYMS, auditLog: SYMS.map((s, i) => ({ kind: 'wait', symbol: s, score: 40, failures: f, at: i + 1 })) });
  assert.equal(setupIssues(rows).length, 1);
  assert.ok(!rowSummary(rows[0]).toLowerCase().includes('balance'));
});

test('row summary says how far a market is from qualifying', () => {
  const row = buildLedger({ symbols: ['BTCUSDT'], labelOf: label, auditLog: [{ kind: 'wait', symbol: 'BTCUSDT', score: 42, failures: ['score 42 < 75', 'core agent smc opposes'], at: 1 }] })[0];
  assert.equal(rowSummary(row), 'Needs 33 more points to qualify. Smart-money agent disagrees with the setup.');
});

test('headline names the closest market, or says the engine is warming up', () => {
  assert.match(headline(buildLedger({ symbols: SYMS, auditLog: [] })), /warming up/);
  const rows = buildLedger({ symbols: SYMS, labelOf: label, auditLog: [
    { kind: 'wait', symbol: 'XAUUSD', score: 62, failures: ['score 62 < 75'], at: 1 },
    { kind: 'wait', symbol: 'BTCUSDT', score: 40, failures: ['score 40 < 75'], at: 1 },
  ] });
  assert.equal(headline(rows), 'Nothing qualifies right now. Gold is closest at 62 of 75.');
});

test('ago formats freshness without lying about the future', () => {
  const now = 1_000_000;
  assert.equal(ago(now - 2000, now), 'just now');
  assert.equal(ago(now - 30000, now), '30s ago');
  assert.equal(ago(now + 5000, now), 'just now');
  assert.equal(ago(null, now), null);
});
