import React, { useEffect, useRef, useState } from 'react';
import { createChart, CrosshairMode, LineStyle } from 'lightweight-charts';

// Our own chart, fed by the SAME candles the scanner reads, so what you see is exactly what the
// backend analyses: support/resistance, the selected setup's entry/stop/targets, setup markers,
// and the 12-bar statistical forecast band are drawn on top of live price.

const css = (el, name, fallback) => (el && getComputedStyle(el).getPropertyValue(name).trim()) || fallback;
const sec = (ms) => Math.floor(Number(ms) / 1000);

function emaSeries(candles, period) {
  const out = [];
  const k = 2 / (period + 1);
  let acc = null;
  candles.forEach((c, i) => {
    if (i < period - 1) return;
    acc = acc == null ? candles.slice(0, period).reduce((s, x) => s + x.close, 0) / period : c.close * k + acc * (1 - k);
    out.push({ time: c.time, value: acc });
  });
  return out;
}

export default function ScanChart({ symbol, timeframe, fetcher, detail, opps, selected, theme, height = 520, compact = false }) {
  const wrap = useRef(null);
  const api = useRef({});
  const lines = useRef([]);
  const candlesRef = useRef([]);
  const [empty, setEmpty] = useState(true);

  // create once
  useEffect(() => {
    const el = wrap.current;
    if (!el) return undefined;
    const text = css(el, '--textDim', '#8a93a3');
    const grid = css(el, '--border', '#232a36');
    const chart = createChart(el, {
      height,
      layout: { background: { color: 'transparent' }, textColor: text, fontFamily: 'inherit' },
      grid: { vertLines: { color: grid }, horzLines: { color: grid } },
      rightPriceScale: { borderColor: grid },
      timeScale: { borderColor: grid, timeVisible: true, secondsVisible: false },
      crosshair: { mode: CrosshairMode.Normal },
      // One finger scrolls the PAGE (not the chart) so the chart never traps a phone user;
      // two fingers pinch-zoom, and a horizontal drag still pans through history.
      handleScroll: { vertTouchDrag: false, horzTouchDrag: true, mouseWheel: true, pressedMouseMove: true },
      handleScale: { pinch: true, mouseWheel: true, axisPressedMouseMove: true },
      autoSize: true,
    });
    const up = css(el, '--emerald', '#56C7A8');
    const dn = css(el, '--coral', '#EE7566');
    const candle = chart.addCandlestickSeries({
      upColor: up, downColor: dn, borderUpColor: up, borderDownColor: dn, wickUpColor: up, wickDownColor: dn,
    });
    const e20 = chart.addLineSeries({ color: css(el, '--blue', '#7DA6D6'), lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
    const e50 = chart.addLineSeries({ color: css(el, '--gold', '#E3B04B'), lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
    api.current = { chart, candle, e20, e50 };
    return () => { chart.remove(); api.current = {}; lines.current = []; };
    // Created once. autoSize follows the container, so a rotate or resize must not rebuild
    // the chart: a rebuilt one only ever received the last few live candles.
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // theme change -> recolour
  useEffect(() => {
    const { chart } = api.current;
    const el = wrap.current;
    if (!chart || !el) return;
    const text = css(el, '--textDim', '#8a93a3');
    const grid = css(el, '--border', '#232a36');
    chart.applyOptions({
      layout: { textColor: text }, grid: { vertLines: { color: grid }, horzLines: { color: grid } },
      rightPriceScale: { borderColor: grid }, timeScale: { borderColor: grid },
    });
  }, [theme]);

  // candles: full load on symbol/timeframe change, then cheap live updates
  useEffect(() => {
    let dead = false;
    let first = true;
    const load = async () => {
      try {
        const j = await fetcher(`/api/candles?symbol=${symbol}&timeframe=${timeframe}&limit=${first ? 500 : 6}`, 10000);
        if (dead || !api.current.candle || !j?.candles?.length) return;
        const rows = j.candles.map((c) => ({ time: sec(c.time), open: c.open, high: c.high, low: c.low, close: c.close }));
        if (first) {
          candlesRef.current = rows;
          const px = rows[rows.length - 1].close;
          const precision = px >= 1000 ? 2 : px >= 10 ? 3 : 5;       // gold/BTC 2dp, JPY pairs & ETF 3dp, FX 5dp
          api.current.candle.applyOptions({ priceFormat: { type: 'price', precision, minMove: 10 ** -precision } });
          api.current.candle.setData(rows);
          setEmpty(false);
          api.current.chart.timeScale().fitContent();
          first = false;
        } else {
          rows.forEach((r) => {
            api.current.candle.update(r);
            const arr = candlesRef.current;
            const last = arr[arr.length - 1];
            if (last && last.time === r.time) arr[arr.length - 1] = r;
            else if (!last || r.time > last.time) arr.push(r);
          });
        }
        api.current.e20.setData(emaSeries(candlesRef.current, 20));
        api.current.e50.setData(emaSeries(candlesRef.current, 50));
      } catch (_) { /* keep last good chart; the next tick retries */ }
    };
    candlesRef.current = [];
    setEmpty(true);
    api.current.candle?.setData([]);
    load();
    const id = setInterval(load, 4000);
    return () => { dead = true; clearInterval(id); };
  }, [symbol, timeframe, fetcher]);

  // overlays: levels, forecast band, selected setup, markers
  useEffect(() => {
    const { candle } = api.current;
    const el = wrap.current;
    if (!candle || !el) return;
    lines.current.forEach((l) => { try { candle.removePriceLine(l); } catch (_) { /* already gone */ } });
    lines.current = [];
    const add = (price, color, title, style = LineStyle.Dashed, width = 1) => {
      if (price == null || !Number.isFinite(Number(price))) return;
      lines.current.push(candle.createPriceLine({ price: Number(price), color, lineWidth: width, lineStyle: style, axisLabelVisible: true, title }));
    };
    const up = css(el, '--emerald', '#56C7A8');
    const dn = css(el, '--coral', '#EE7566');
    const blue = css(el, '--blue', '#7DA6D6');
    const gold = css(el, '--gold', '#E3B04B');
    const read = detail?.read;
    (read?.supports || []).slice(0, compact ? 2 : 3).forEach((l) => add(l.price, up, `S×${l.touches}`, LineStyle.Dashed));
    (read?.resistances || []).slice(0, compact ? 2 : 3).forEach((l) => add(l.price, dn, `R×${l.touches}`, LineStyle.Dashed));
    if (read?.forecast) {
      add(read.forecast.p75, blue, compact ? `${Math.round(read.forecast.probUp * 100)}% up` : `12-bar p75 · ${Math.round(read.forecast.probUp * 100)}% up`, LineStyle.Dotted);
      add(read.forecast.p25, blue, compact ? 'p25' : '12-bar p25', LineStyle.Dotted);
    }
    if (selected && selected.symbol === symbol && selected.timeframe === timeframe) {
      add(selected.entry, '#ffffff', compact ? 'ENTRY' : `ENTRY ${selected.direction}`, LineStyle.Solid, 2);
      add(selected.stop, dn, 'STOP', LineStyle.Solid, 2);
      add(selected.target1, up, compact ? 'T1' : 'T1 1.5R', LineStyle.Solid, 2);
      add(selected.target2, gold, compact ? 'T2' : 'T2 2.5R', LineStyle.Solid, 1);
    }
    const mk = (opps || [])
      .filter((o) => o.symbol === symbol && o.timeframe === timeframe)
      .map((o) => ({
        time: sec(o.triggeredAt), position: o.direction === 'BUY' ? 'belowBar' : 'aboveBar',
        color: o.direction === 'BUY' ? up : dn, shape: o.direction === 'BUY' ? 'arrowUp' : 'arrowDown',
        text: compact ? o.grade : `${o.grade} ${o.setupLabel}`,
      }))
      .sort((a, b) => a.time - b.time);
    try { candle.setMarkers(mk); } catch (_) { /* markers need existing bars */ }
  }, [detail, opps, selected, symbol, timeframe, theme, compact]);

  // contain: stops the canvas holding the page wide after a rotate
  return (
    <div style={{ position: 'relative', minWidth: 0, contain: 'inline-size' }}>
      <div ref={wrap} className="sc-chart" style={{ height }} role="img" aria-label={`${symbol} ${timeframe} chart with scanner overlays`} />
      {empty && <div className="sc-empty" role="status" style={{ position: 'absolute', inset: 0, display: 'grid', placeContent: 'center' }}>Waiting for price history for this market…</div>}
    </div>
  );
}
