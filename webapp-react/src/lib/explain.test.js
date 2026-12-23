import test from 'node:test';
import assert from 'node:assert/strict';
import { explainFailure, buildLedger, headline, rowSummary, setupIssues, isClose, ago } from './explain.js';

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

const wait = (score, missing = [], over = {}) => ({ status: 'WAIT', lean: 'LONG', score, scoreNeeded: 75, missing, at: 1, ...over });
const ledger = (verdicts, extra = {}) => buildLedger({ symbols: SYMS, labelOf: label, verdicts, ...extra });
const one = (v, extra = {}) => buildLedger({ symbols: ['EURUSD'], verdicts: v ? { EURUSD: v } : {}, ...extra })[0];

test('ledger: the verdict is decided by the score against that market bar', () => {
  const by = Object.fromEntries(ledger({
    XAUUSD: wait(51, [], { scoreNeeded: 62 }),
    BTCUSDT: wait(80, ['risk evaluation rejected']),
  }).map((r) => [r.symbol, r]));
  assert.equal(by.XAUUSD.verdict, 'waiting');
  assert.equal(by.XAUUSD.threshold, 62);            // read from the engine, not assumed
  assert.equal(by.BTCUSDT.verdict, 'blocked');
  assert.equal(by.EURUSD.verdict, 'pending');
});

test('a market within reach of its bar reads as getting close', () => {
  assert.equal(one(wait(65)).verdict, 'near');
  assert.equal(one(wait(64.9)).verdict, 'waiting');
  assert.equal(isClose(75, 75), false);
  assert.equal(rowSummary(one(wait(70, ['score 70 < 75']))), 'Only 5 more points to qualify.');
});

test('every analysed market says which way it leans, and only those', () => {
  assert.equal(one(wait(60)).lean, 'BUY');
  assert.equal(one(wait(60, [], { lean: 'SHORT' })).lean, 'SELL');
  assert.equal(one(wait(51, [], { lean: 'NEUTRAL' })).lean, 'NEUTRAL');
  assert.equal(one({ status: 'NO_DATA', lean: 'NEUTRAL', score: null, missing: ['no live price'] }).lean, null);
  assert.equal(one({ status: 'ERROR', lean: 'NEUTRAL', score: null, missing: ['boom'] }).verdict, 'error');
});

test('the engine verdict outranks a stored signal, which only fills in before the first cycle', () => {
  const signals = [{ symbol: 'EURUSD', action: 'BUY' }];
  assert.equal(one(wait(55, [], { lean: 'SHORT' }), { signals }).verdict, 'waiting');
  const booting = one(null, { signals });
  assert.equal(booting.verdict, 'signal');
  assert.equal(booting.side, 'BUY');
  assert.equal(one(null, { signals: [{ symbol: 'EURUSD', action: 'BUY', status: 'closed' }] }).verdict, 'pending');
});

test('account-setup problems are reported once, not on every row', () => {
  const f = ['score 40 < 75', 'account balance unknown — set ACCOUNT_BALANCE or sync the EA'];
  const rows = ledger(Object.fromEntries(SYMS.map((s) => [s, wait(40, f)])));
  assert.equal(setupIssues(rows).length, 1);
  assert.ok(!rowSummary(rows[0]).toLowerCase().includes('balance'));
});

test('row summary says how far a market is from qualifying', () => {
  const row = one(wait(42, ['score 42 < 75', 'core agent smc opposes']));
  assert.equal(rowSummary(row), 'Needs 33 more points to qualify. Smart-money agent disagrees with the setup.');
});

test('headline names the closest market, or says the engine is warming up', () => {
  assert.match(headline(ledger({})), /warming up/);
  const rows = ledger({ XAUUSD: wait(62), BTCUSDT: wait(40) });
  assert.equal(headline(rows), 'Nothing qualifies right now. Gold is closest at 62 of 75.');
});

test('ago formats freshness without lying about the future', () => {
  const now = 1_000_000;
  assert.equal(ago(now - 2000, now), 'just now');
  assert.equal(ago(now - 30000, now), '30s ago');
  assert.equal(ago(now + 5000, now), 'just now');
  assert.equal(ago(null, now), null);
});
