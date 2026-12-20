import React, { useEffect, useMemo, useState, useCallback } from 'react';
import LiveChart from './LiveChart.jsx';
import TradingViewFrame from './TradingViewFrame.jsx';
import { tickAgeMs, freshnessOf, formatAge } from '../../lib/freshness.js';

const TIMEFRAMES = ['M15', 'H1', 'H4', 'D1'];
const isFire = (a) => ['BUY', 'SELL', 'LONG', 'SHORT'].includes(String(a || '').toUpperCase());
const typing = (e) => /^(INPUT|TEXTAREA|SELECT)$/.test(e.target?.tagName || '') || e.target?.isContentEditable;

function ago(ts, now) {
  const s = Math.max(0, Math.floor((now - ts) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export default function ChartDesk({
  symbols, labelOf, decimalsOf, fmtPrice, fmtPct, quotes, prices, changes, signals, theme, now,
  symbol, onSymbolChange, fetchCandles, sourceLabel,
}) {
  const [timeframe, setTimeframe] = useState('M15');
  const [engine, setEngine] = useState('tradingview'); // tradingview | native
  const active = symbols.includes(symbol) ? symbol : symbols[0];
  const quote = quotes?.[active];
  const last = Number.isFinite(Number(quote?.price)) ? Number(quote.price) : (Number.isFinite(prices?.[active]) ? prices[active] : null);
  const age = tickAgeMs(quote, now);
  const fresh = freshnessOf(age);
  const change = changes?.[active] ?? null;

  const fired = useMemo(
    () => (signals || [])
      .filter((s) => s.symbol === active && isFire(s.action))
      .sort((a, b) => (b.timestamp || 0) - (a.timestamp || 0))
      .slice(0, 12),
    [signals, active],
  );
  const latest = fired[0];

  const step = useCallback((d) => {
    const i = symbols.indexOf(active);
    onSymbolChange(symbols[(i + d + symbols.length) % symbols.length]);
  }, [symbols, active, onSymbolChange]);

  useEffect(() => {
    const onKey = (e) => {
      if (typing(e) || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === 'ArrowDown' || e.key === 'ArrowRight') { e.preventDefault(); step(1); }
      else if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') { e.preventDefault(); step(-1); }
      else if (e.key >= '1' && e.key <= String(TIMEFRAMES.length)) setTimeframe(TIMEFRAMES[Number(e.key) - 1]);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [step]);

  const dir = change == null ? 'flat' : change > 0 ? 'up' : change < 0 ? 'down' : 'flat';

  return (
    <div className="cd">
      <nav className="omni-panel cd-rail" aria-label="Markets">
        {symbols.map((s) => {
          const q = quotes?.[s];
          const p = Number.isFinite(Number(q?.price)) ? Number(q.price) : prices?.[s];
          const c = changes?.[s] ?? null;
          const fr = freshnessOf(tickAgeMs(q, now));
          return (
            <button key={s} type="button" className={`cd-sym${s === active ? ' is-on' : ''}`} aria-current={s === active ? 'true' : undefined} onClick={() => onSymbolChange(s)}>
              <b>{labelOf(s)}</b>
              <span className="px">{p == null ? '—' : fmtPrice(s, p)}</span>
              <span className="sub">{fr === 'stale' ? 'stale' : sourceLabel(q?.source)}</span>
              <span className="chg" style={{ color: c == null ? 'var(--textFaint)' : c >= 0 ? 'var(--emerald)' : 'var(--coral)' }}>{c == null ? '' : fmtPct(c)}</span>
            </button>
          );
        })}
      </nav>

      <section className="omni-panel cd-main" aria-label={`${labelOf(active)} chart`}>
        <div className="cd-bar">
          <span className="cd-title">{labelOf(active)}</span>
          <span className="cd-last" style={{ color: fresh === 'stale' ? 'var(--textFaint)' : 'var(--text)' }}>{last == null ? 'NO DATA' : fmtPrice(active, last)}</span>
          {change != null && <span className="cd-meta" style={{ color: dir === 'up' ? 'var(--emerald)' : dir === 'down' ? 'var(--coral)' : undefined }}>{fmtPct(change)}</span>}
          <span className="cd-meta">
            {quote?.source ? sourceLabel(quote.source) : ''}
            {fresh === 'stale' ? ` · STALE ${formatAge(age)}` : fresh === 'unknown' || age == null ? '' : ` · ${formatAge(age)} old`}
          </span>
          <div className="cd-seg" role="group" aria-label="Timeframe">
            {TIMEFRAMES.map((t) => (
              <button key={t} type="button" aria-pressed={t === timeframe} onClick={() => setTimeframe(t)}>{t}</button>
            ))}
          </div>
          <div className="cd-seg" role="group" aria-label="Chart engine" style={{ marginLeft: 0 }}>
            <button type="button" aria-pressed={engine === 'tradingview'} onClick={() => setEngine('tradingview')}>TradingView</button>
            <button type="button" aria-pressed={engine === 'native'} onClick={() => setEngine('native')}>Omnicee</button>
          </div>
        </div>
        {engine === 'native' ? (
          <LiveChart
            symbol={active} timeframe={timeframe} quote={quote} now={now} signals={fired} theme={theme}
            decimals={decimalsOf(active)} fetchCandles={fetchCandles} onOpenFallback={() => setEngine('tradingview')}
          />
        ) : (
          <TradingViewFrame symbol={active} timeframe={timeframe} theme={theme} />
        )}
      </section>

      <aside className="cd-side" aria-label="Signals for this market">
        <div className="omni-panel cd-card">
          <h3>Latest signal</h3>
          {latest ? (
            <dl className="cd-kv">
              <dt>Direction</dt><dd><span className={`cd-dir ${latest.action === 'BUY' || latest.action === 'LONG' ? 'buy' : 'sell'}`}>{latest.action}</span></dd>
              <dt>Entry</dt><dd>{latest.entry != null ? fmtPrice(active, latest.entry) : '—'}</dd>
              <dt>Stop</dt><dd>{latest.stopLoss != null ? fmtPrice(active, latest.stopLoss) : '—'}</dd>
              {(latest.targets || []).slice(0, 3).map((t, i) => (<React.Fragment key={i}><dt>Target {i + 1}</dt><dd>{fmtPrice(active, t)}</dd></React.Fragment>))}
              <dt>Score</dt><dd>{Math.round(Number(latest.score) || 0)} / 100</dd>
              <dt>Timeframe</dt><dd>{latest.timeframe || '—'}</dd>
              <dt>Issued</dt><dd>{latest.timestamp ? ago(latest.timestamp, now) : '—'}</dd>
            </dl>
          ) : (
            <p className="cd-empty">No signal for {labelOf(active)} yet. The engine scans continuously and only publishes when its rules pass.</p>
          )}
        </div>
        {fired.length > 1 && (
          <div className="omni-panel cd-card">
            <h3>Recent</h3>
            <dl className="cd-kv">
              {fired.slice(1, 7).map((s, i) => (
                <React.Fragment key={s.id || i}>
                  <dt>{s.timestamp ? ago(s.timestamp, now) : '—'}</dt>
                  <dd style={{ color: s.action === 'BUY' || s.action === 'LONG' ? 'var(--emerald)' : 'var(--coral)' }}>{s.action} · {Math.round(Number(s.score) || 0)}</dd>
                </React.Fragment>
              ))}
            </dl>
          </div>
        )}
        <p className="cd-empty" style={{ padding: '0 4px' }}>Signals are model output, not advice. Arrow keys switch market, 1–4 switch timeframe.</p>
      </aside>
    </div>
  );
}
