import React, { useEffect, useRef, useState } from 'react';

/** The exact symbols this app already used when TradingView charts were loading for you. */
export const TV_SYMBOL = {
  XAUUSD: 'OANDA:XAUUSD',
  EURUSD: 'OANDA:EURUSD',
  GBPUSD: 'OANDA:GBPUSD',
  USDJPY: 'OANDA:USDJPY',
  BTCUSDT: 'BINANCE:BTCUSDT',
  ETHUSDT: 'BINANCE:ETHUSDT',
  USOIL: 'TVC:USOIL',
  UUP: 'AMEX:UUP',
};

const TV_INTERVAL = { M15: '15', H1: '60', H4: '240', D1: 'D' };

function loadTvScript() {
  return new Promise((resolve) => {
    if (window.TradingView) { resolve(); return; }
    const existing = document.querySelector('script[data-omni-tv]');
    if (existing) { existing.addEventListener('load', () => resolve(), { once: true }); return; }
    const s = document.createElement('script');
    s.src = 'https://s3.tradingview.com/tv.js';
    s.async = true;
    s.dataset.omniTv = '1';
    s.onload = () => resolve();
    s.onerror = () => resolve();
    document.head.appendChild(s);
  });
}

/** TradingView's own full chart, kept as an alternative to the native chart. */
export default function TradingViewFrame({ symbol, timeframe, theme }) {
  const hostRef = useRef(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let cancelled = false;
    setFailed(false);
    const id = `tv_${symbol}_${Math.random().toString(36).slice(2, 8)}`;
    loadTvScript().then(() => {
      const host = hostRef.current;
      if (cancelled || !window.TradingView || !host) return;
      host.innerHTML = '';
      const box = document.createElement('div');
      box.id = id;
      box.style.cssText = 'width:100%;height:100%';
      host.appendChild(box);
      try {
        // eslint-disable-next-line no-new
        new window.TradingView.widget({
          autosize: true, symbol: TV_SYMBOL[symbol] || symbol, interval: TV_INTERVAL[timeframe] || '15',
          timezone: 'Etc/UTC', theme: theme === 'light' ? 'light' : 'dark', style: '1', locale: 'en',
          toolbar_bg: theme === 'light' ? '#eef1f6' : '#05070c', enable_publishing: false,
          hide_side_toolbar: window.innerWidth < 768, allow_symbol_change: false, withdateranges: true,
          studies: ['STD;EMA'], container_id: id,
        });
      } catch (e) { console.warn('[TV]', e.message); }
    });
    // If TradingView never puts its frame on the page, say so instead of leaving a dead box.
    const watchdog = setTimeout(() => {
      if (!cancelled && !hostRef.current?.querySelector('iframe')) setFailed(true);
    }, 15000);
    return () => { cancelled = true; clearTimeout(watchdog); if (hostRef.current) hostRef.current.innerHTML = ''; };
  }, [symbol, timeframe, theme, attempt]);
  return (
    <div className="cd-canvas">
      <div ref={hostRef} className="cd-host" />
      {failed && (
        <div className="cd-state" role="alert">
          <strong>CHART DID NOT LOAD</strong>
          <p>TradingView could not be reached from this device. Check your connection or any ad/tracker blocker, then try again.</p>
          <button type="button" className="cd-btn" onClick={() => setAttempt((n) => n + 1)}>Try again</button>
          <a className="cd-btn" href={`https://www.tradingview.com/chart/?symbol=${encodeURIComponent(TV_SYMBOL[symbol] || symbol)}`} target="_blank" rel="noopener noreferrer">Open on TradingView</a>
        </div>
      )}
    </div>
  );
}
