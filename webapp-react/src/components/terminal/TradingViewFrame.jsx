import React, { useEffect, useRef } from 'react';

/** Symbols that TradingView's free embed is allowed to serve (broker-specific OANDA/FXCM feeds are not). */
export const TV_SYMBOL = {
  XAUUSD: 'FX_IDC:XAUUSD',
  EURUSD: 'FX_IDC:EURUSD',
  GBPUSD: 'FX_IDC:GBPUSD',
  USDJPY: 'FX_IDC:USDJPY',
  BTCUSDT: 'BINANCE:BTCUSDT',
  ETHUSDT: 'BINANCE:ETHUSDT',
  USOIL: 'TVC:USOIL',
  UUP: 'TVC:DXY',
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
  useEffect(() => {
    let cancelled = false;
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
          toolbar_bg: 'transparent', backgroundColor: 'rgba(0,0,0,0)', enable_publishing: false,
          hide_side_toolbar: window.innerWidth < 768, allow_symbol_change: false, withdateranges: true,
          studies: ['STD;EMA'], container_id: id,
        });
      } catch (e) { console.warn('[TV]', e.message); }
    });
    return () => { cancelled = true; if (hostRef.current) hostRef.current.innerHTML = ''; };
  }, [symbol, timeframe, theme]);
  return <div className="cd-canvas"><div ref={hostRef} className="cd-host" /></div>;
}
