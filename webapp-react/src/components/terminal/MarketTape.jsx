import React, { memo } from 'react';
import { tickAgeMs, freshnessOf, formatAge } from '../../lib/freshness.js';

function pickPrice(quote, fallback) {
  const p = quote?.price ?? fallback;
  return Number.isFinite(Number(p)) && p !== null ? Number(p) : null;
}

const TapeItem = memo(function TapeItem({ sym, label, price, change, flash, quote, now, fmtPrice, fmtPct, onSelect, hidden }) {
  const age = tickAgeMs(quote, now);
  const fresh = freshnessOf(age);
  const stale = fresh === 'stale';
  const dir = change == null ? 'flat' : change > 0 ? 'up' : change < 0 ? 'down' : 'flat';
  const arrow = dir === 'up' ? '▲' : dir === 'down' ? '▼' : '';
  return (
    <button
      type="button"
      className={`tp-item${stale ? ' is-stale' : ''}`}
      onClick={() => onSelect?.(sym)}
      tabIndex={hidden ? -1 : 0}
      aria-label={price == null
        ? `${label}: no data`
        : `${label} ${fmtPrice(sym, price)}${stale ? `, stale for ${formatAge(age)}` : ''}. Open chart`}
    >
      <span className="tp-sym">{label}</span>
      {price == null ? (
        <span className="tp-nodata">NO DATA</span>
      ) : (
        <>
          <span key={flash ? `${flash}-${price}` : 'static'} className={`tp-px${flash ? ` flash-${flash}` : ''}`}>{fmtPrice(sym, price)}</span>
          {change != null && <span className={`tp-chg ${dir}`}>{arrow} {fmtPct(change)}</span>}
          {fresh !== 'unknown' && <span className={`tp-dot ${fresh}`} aria-hidden="true" />}
          {stale && <span className="tp-stale">STALE {formatAge(age)}</span>}
        </>
      )}
    </button>
  );
});

/**
 * Live market tape. Every price carries the age of its last tick: fresh ones pulse green,
 * stale ones are struck through and labelled with how long ago they stopped, and a symbol
 * with no price says NO DATA rather than showing a stand-in value.
 */
export default function MarketTape({ symbols, labelOf, fmtPrice, fmtPct, quotes, prices, changes, flash, now, onSelect }) {
  const group = (hidden) => (
    <div className="tp-group" aria-hidden={hidden || undefined}>
      {symbols.map((sym) => (
        <TapeItem
          key={sym}
          sym={sym}
          label={labelOf(sym)}
          price={pickPrice(quotes?.[sym], prices?.[sym])}
          change={changes?.[sym] ?? null}
          flash={flash?.[sym]}
          quote={quotes?.[sym]}
          now={now}
          fmtPrice={fmtPrice}
          fmtPct={fmtPct}
          onSelect={onSelect}
          hidden={hidden}
        />
      ))}
    </div>
  );
  return (
    <div className="tp-wrap" role="region" aria-label="Live market prices">
      <div className="tp-track" style={{ '--tp-dur': `${Math.max(30, symbols.length * 7)}s` }}>
        {group(false)}
        {group(true)}
      </div>
    </div>
  );
}
