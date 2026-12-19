import React, { useEffect, useRef, useState, useCallback } from 'react';
import { createChart, CrosshairMode, LineStyle } from 'lightweight-charts';
import { freshnessOf, tickAgeMs } from '../../lib/freshness.js';

export const TF_MS = { M15: 900_000, H1: 3_600_000, H4: 14_400_000, D1: 86_400_000 };
const REFRESH_MS = 30_000;

const PALETTES = {
  dark: {
    text: '#9aa8bd', grid: 'rgba(255,255,255,0.045)', border: 'rgba(255,255,255,0.09)',
    up: '#19d3a2', down: '#ff4d6a', ema1: '#ffb02e', ema2: '#6ea8ff', crosshair: 'rgba(255,255,255,0.32)',
    volUp: 'rgba(25,211,162,0.16)', volDown: 'rgba(255,77,106,0.16)', entry: '#6ea8ff',
  },
  light: {
    text: '#435068', grid: 'rgba(15,23,42,0.06)', border: 'rgba(15,23,42,0.14)',
    up: '#0b8f6c', down: '#d2304c', ema1: '#a86a00', ema2: '#2563c9', crosshair: 'rgba(15,23,42,0.4)',
    volUp: 'rgba(11,143,108,0.25)', volDown: 'rgba(210,48,76,0.25)', entry: '#2563c9',
  },
};

/** Backend rows are ms-epoch; lightweight-charts wants UTC seconds, strictly ascending, no duplicates. */
export function toSeries(rows) {
  const byTime = new Map();
  for (const r of rows || []) {
    const t = Math.floor(Number(r.time) / 1000);
    const o = Number(r.open), h = Number(r.high), l = Number(r.low), c = Number(r.close);
    if (![t, o, h, l, c].every(Number.isFinite)) continue;
    byTime.set(t, { time: t, open: o, high: h, low: l, close: c, volume: Number(r.volume) || 0 });
  }
  return [...byTime.values()].sort((a, b) => a.time - b.time);
}

export function ema(values, period) {
  const k = 2 / (period + 1);
  const out = [];
  let prev = null;
  values.forEach((v, i) => {
    prev = prev == null ? v.close : v.close * k + prev * (1 - k);
    if (i >= period - 1) out.push({ time: v.time, value: prev });
  });
  return out;
}

/** Folds one live tick into the candle list, exactly like the backend's CandleStore does. */
export function applyTick(candles, price, tickMs, tfMs) {
  if (!candles.length || !Number.isFinite(price)) return null;
  const bucket = Math.floor(tickMs / tfMs) * (tfMs / 1000);
  const last = candles[candles.length - 1];
  if (bucket < last.time) return null;
  if (bucket === last.time) {
    last.high = Math.max(last.high, price);
    last.low = Math.min(last.low, price);
    last.close = price;
    return last;
  }
  const next = { time: bucket, open: price, high: price, low: price, close: price, volume: 0 };
  candles.push(next);
  return next;
}

function nearestIndex(candles, tSec) {
  let lo = 0, hi = candles.length - 1, best = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (candles[mid].time <= tSec) { best = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return best;
}

export default function LiveChart({ symbol, timeframe, quote, now, signals, theme, decimals, fetchCandles, onOpenFallback }) {
  const hostRef = useRef(null);
  const api = useRef({});
  const candles = useRef([]);
  const lines = useRef([]);
  const [status, setStatus] = useState('loading'); // loading | ready | empty | error
  const [detail, setDetail] = useState('');
  const [legend, setLegend] = useState(null);
  const [reload, setReload] = useState(0);
  const pal = PALETTES[theme === 'light' ? 'light' : 'dark'];
  const tfMs = TF_MS[timeframe] || TF_MS.M15;

  // chart instance — rebuilt only when the theme or price precision changes
  useEffect(() => {
    const el = hostRef.current;
    if (!el) return undefined;
    const chart = createChart(el, {
      autoSize: true,
      layout: { background: { color: 'transparent' }, textColor: pal.text, fontFamily: "'JetBrains Mono Variable', ui-monospace, monospace", fontSize: 11 },
      grid: { vertLines: { color: pal.grid }, horzLines: { color: pal.grid } },
      crosshair: { mode: CrosshairMode.Normal, vertLine: { color: pal.crosshair, labelBackgroundColor: '#1b2436' }, horzLine: { color: pal.crosshair, labelBackgroundColor: '#1b2436' } },
      rightPriceScale: { borderColor: pal.border, scaleMargins: { top: 0.08, bottom: 0.22 } },
      timeScale: { borderColor: pal.border, timeVisible: true, secondsVisible: false, rightOffset: 6 },
      handleScale: { axisPressedMouseMove: true },
    });
    const minMove = 1 / 10 ** decimals;
    const price = chart.addCandlestickSeries({
      upColor: pal.up, downColor: pal.down, wickUpColor: pal.up, wickDownColor: pal.down, borderVisible: false,
      priceFormat: { type: 'price', precision: decimals, minMove },
    });
    const volume = chart.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: 'vol', lastValueVisible: false, priceLineVisible: false });
    chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.86, bottom: 0 } });
    const e1 = chart.addLineSeries({ color: pal.ema1, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    const e2 = chart.addLineSeries({ color: pal.ema2, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    api.current = { chart, price, volume, e1, e2 };
    chart.subscribeCrosshairMove((p) => {
      const bar = p.seriesData?.get(price);
      if (bar) setLegend(bar);
      else setLegend(null);
    });
    if (candles.current.length) paint(false);
    return () => { chart.remove(); api.current = {}; lines.current = []; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [theme, decimals]);

  const paint = useCallback((fit) => {
    const a = api.current;
    if (!a.chart) return;
    const data = candles.current;
    a.price.setData(data);
    a.volume.setData(data.map((c) => ({ time: c.time, value: c.volume, color: c.close >= c.open ? pal.volUp : pal.volDown })));
    a.e1.setData(ema(data, 20));
    a.e2.setData(ema(data, 50));
    if (fit) a.chart.timeScale().fitContent();
  }, [pal]);

  // load candles when the market or timeframe changes; keep refreshing quietly
  useEffect(() => {
    let dead = false;
    setStatus('loading');
    setDetail('');
    candles.current = [];
    const load = async (first) => {
      try {
        const r = await fetchCandles(symbol, timeframe);
        if (dead) return;
        const rows = toSeries(r?.candles);
        if (!rows.length) {
          if (first) { setStatus('empty'); setDetail(r?.note || ''); }
          return;
        }
        candles.current = rows;
        paint(first);
        setStatus('ready');
      } catch (e) {
        if (dead) return;
        if (first || !candles.current.length) { setStatus('error'); setDetail(e?.message === 'AUTH_REQUIRED' ? 'Your session expired. Sign in again.' : (e?.message || 'Request failed')); }
      }
    };
    load(true);
    const iv = setInterval(() => { if (!document.hidden) load(false); }, REFRESH_MS);
    return () => { dead = true; clearInterval(iv); };
  }, [symbol, timeframe, fetchCandles, paint, reload]);

  // live ticks fold into the last candle — but only ticks the server says are recent
  useEffect(() => {
    const a = api.current;
    if (status !== 'ready' || !a.chart || !quote) return;
    const age = tickAgeMs(quote, now);
    if (freshnessOf(age) === 'stale') return;
    const bar = applyTick(candles.current, Number(quote.price), Number(quote.ts) || Date.now(), tfMs);
    if (!bar) return;
    a.price.update(bar);
    a.volume.update({ time: bar.time, value: bar.volume, color: bar.close >= bar.open ? pal.volUp : pal.volDown });
    const lastE1 = ema(candles.current, 20).pop();
    const lastE2 = ema(candles.current, 50).pop();
    if (lastE1) a.e1.update(lastE1);
    if (lastE2) a.e2.update(lastE2);
  }, [quote?.price, quote?.ts, status, tfMs, pal, now]);

  // latest signal for this market: entry / stop / targets as price lines, history as markers
  useEffect(() => {
    const a = api.current;
    if (status !== 'ready' || !a.price) return;
    lines.current.forEach((l) => { try { a.price.removePriceLine(l); } catch (_) {} });
    lines.current = [];
    const latest = signals?.[0];
    if (latest) {
      const add = (p, color, title, style) => {
        if (!Number.isFinite(Number(p)) || Number(p) <= 0) return;
        lines.current.push(a.price.createPriceLine({ price: Number(p), color, lineWidth: 1, lineStyle: style, axisLabelVisible: true, title }));
      };
      add(latest.entry, pal.entry, 'ENTRY', LineStyle.Solid);
      add(latest.stopLoss, pal.down, 'SL', LineStyle.Dashed);
      (latest.targets || []).slice(0, 3).forEach((t, i) => add(t, pal.up, `TP${i + 1}`, LineStyle.Dashed));
    }
    const marks = [];
    for (const s of signals || []) {
      const idx = nearestIndex(candles.current, Math.floor(Number(s.timestamp) / 1000));
      if (idx < 0) continue;
      const buy = s.action === 'BUY';
      marks.push({ time: candles.current[idx].time, position: buy ? 'belowBar' : 'aboveBar', shape: buy ? 'arrowUp' : 'arrowDown', color: buy ? pal.up : pal.down, text: `${s.action} ${Math.round(Number(s.score) || 0)}` });
    }
    const uniq = new Map();
    marks.forEach((m) => uniq.set(`${m.time}${m.shape}`, m));
    a.price.setMarkers([...uniq.values()].sort((x, y) => x.time - y.time));
  }, [signals, status, pal]);

  const shown = legend || candles.current[candles.current.length - 1];
  const f = (v) => (Number.isFinite(v) ? v.toFixed(decimals) : '—');

  return (
    <div className="cd-canvas">
      <div ref={hostRef} className="cd-host" />
      {status === 'ready' && shown && (
        <div className="cd-legend" aria-label="Candle values">
          <span>O <b>{f(shown.open)}</b></span><span>H <b>{f(shown.high)}</b></span>
          <span>L <b>{f(shown.low)}</b></span><span>C <b>{f(shown.close)}</b></span>
          <span style={{ color: pal.ema1 }}>EMA 20</span><span style={{ color: pal.ema2 }}>EMA 50</span>
        </div>
      )}
      {status === 'loading' && <div className="cd-state cd-skel" role="status"><strong>Loading {symbol} candles</strong></div>}
      {status === 'empty' && (
        <div className="cd-state" role="status">
          <strong>NO CANDLES YET</strong>
          <p>{detail || `The server has no ${timeframe} history for this market yet. Feeds may still be warming up.`}</p>
          <button type="button" className="cd-btn" onClick={() => setReload((n) => n + 1)}>Check again</button>
        </div>
      )}
      {status === 'error' && (
        <div className="cd-state" role="alert">
          <strong>DATA UNAVAILABLE</strong>
          <p>{detail}</p>
          <button type="button" className="cd-btn" onClick={() => setReload((n) => n + 1)}>Retry</button>
          <button type="button" className="cd-btn" onClick={onOpenFallback}>Use TradingView instead</button>
        </div>
      )}
    </div>
  );
}
