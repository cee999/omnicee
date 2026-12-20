import React, { useState, useEffect, useMemo, useRef, useCallback, Component } from 'react';
import { enablePushAlerts } from './lib/push';
import {
  LayoutDashboard, Radio, Globe2, Activity, Flame,
  ScrollText, ChevronRight, ChevronDown, ChevronLeft,
  TrendingUp, CheckCircle2, XCircle,
  Circle, Zap, Database,
  Terminal, Newspaper, Radar,
  Layers, Target,
  Volume2, VolumeX, Sun, Moon, Maximize2, Minimize2, Download,
} from 'lucide-react';
import DecisionDesk from './components/DecisionDesk.jsx';
import ScannerTab, { ScannerStrip } from './components/ScannerTab.jsx';
import './components/login.css';
import { useIsMobile, useSwipe, cycleIndex } from './lib/mobile.js';
import { SystemStatusPanel } from './components/SystemStatusPanel.jsx';
import { OutcomesSection } from './components/OutcomesSection.jsx';
import { errorForResponse } from './lib/http.js';

const SYMBOLS = ['XAUUSD', 'BTCUSDT', 'ETHUSDT', 'EURUSD', 'GBPUSD', 'USDJPY', 'USOIL', 'UUP'];
const SYMBOL_LABEL = { UUP: 'DXY', XAUUSD: 'GOLD', USOIL: 'OIL', BTCUSDT: 'BTC', ETHUSDT: 'ETH' };
function symLabel(s) { return SYMBOL_LABEL[s] || s; }

const BASE_PRICE = {
  EURUSD: 1.0842, GBPUSD: 1.2694, USDJPY: 156.32,
  XAUUSD: 2418.30,
  USOIL: 70,
  UUP: 28, BTCUSDT: 67420.5, ETHUSDT: 3512.8,
};
const DECIMALS = { EURUSD: 4, GBPUSD: 4, USDJPY: 3, XAUUSD: 2, USOIL: 2, UUP: 3, BTCUSDT: 1, ETHUSDT: 2 };
const PIP = { EURUSD: 0.0001, GBPUSD: 0.0001, USDJPY: 0.01, XAUUSD: 0.1, BTCUSDT: 10, ETHUSDT: 1 };

/* ── Audio feedback (fixes "dead silent" UX on mobile / Mini App) ─────────
 * Short Web-Audio chimes for new high-quality signals. No external assets.
 * Preference persisted in localStorage. Respects system mute and user toggle.
 */
const SOUND_PREF_KEY = 'omnicee_sound_enabled';
const THEME_KEY = 'omnicee_theme';
function loadSoundPref() {
  try {
    const v = localStorage.getItem(SOUND_PREF_KEY);
    if (v === null) return true; // default ON so the system is not silent
    return v === '1' || v === 'true';
  } catch (_) { return true; }
}
function saveSoundPref(on) {
  try { localStorage.setItem(SOUND_PREF_KEY, on ? '1' : '0'); } catch (_) {}
}
function loadTheme() {
  try {
    const v = localStorage.getItem(THEME_KEY);
    if (v === 'light' || v === 'dark') return v;
  } catch (_) {}
  try {
    if (typeof window !== 'undefined' && window.matchMedia?.('(prefers-color-scheme: light)').matches) return 'light';
  } catch (_) {}
  return 'dark';
}
function saveTheme(t) {
  try { localStorage.setItem(THEME_KEY, t === 'light' ? 'light' : 'dark'); } catch (_) {}
}
function sourceLabel(src) {
  if (src === 'mt5_ea') return 'MT5';
  if (src === 'tradingview') return 'TV';
  if (src === 'deriv') return 'DERIV';
  if (src === 'finnhub') return 'FH';
  if (src === 'binance') return 'BN';
  return src || '—';
}
function isFireAction(action) {
  const a = String(action || '').toUpperCase();
  return a === 'BUY' || a === 'SELL' || a === 'LONG' || a === 'SHORT';
}

let _audioCtx = null;
function getAudioCtx() {
  if (typeof window === 'undefined') return null;
  if (!_audioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) _audioCtx = new AC();
  }
  return _audioCtx;
}

/** Play a short directional chime. direction: 'BUY' | 'SELL' | 'neutral' */
function playSignalChime(direction = 'neutral') {
  try {
    const ctx = getAudioCtx();
    if (!ctx) return;
    if (ctx.state === 'suspended') ctx.resume().catch(() => {});
    const now = ctx.currentTime;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.connect(gain);
    gain.connect(ctx.destination);
    // Distinct tones: higher for BUY, lower for SELL
    const base = direction === 'BUY' ? 880 : direction === 'SELL' ? 440 : 660;
    osc.type = 'sine';
    osc.frequency.setValueAtTime(base, now);
    osc.frequency.exponentialRampToValueAtTime(base * 1.25, now + 0.08);
    osc.frequency.exponentialRampToValueAtTime(base * 0.9, now + 0.18);
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(0.22, now + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.28);
    osc.start(now);
    osc.stop(now + 0.3);
  } catch (_) { /* audio optional */ }
}

// FIX: the Agent Breakdown panel renders `{s.agreeCount}/8 aligned`, but agreeCount was only ever computed by the demo signal generator further down — api/server.js's db.compactSignal() (the shape both...
function signalScore(s) {
  const raw = typeof s.score === 'object' ? s.score?.final : s.score;
  return Number.isFinite(Number(raw)) ? Number(raw) : 0;
}

function normalizeDirection(action) {
  const a = String(action || 'WAIT').toUpperCase();
  if (a === 'LONG') return 'BUY';
  if (a === 'SHORT') return 'SELL';
  return a;
}

function priceFrom(value, fallback = null) {
  if (typeof value === 'number') return value;
  if (!value || typeof value !== 'object') return fallback;
  const candidates = [value.price, value.midpoint, value.midPoint, value.zoneLow, value.zoneHigh];
  const nums = candidates.map(Number).filter(Number.isFinite);
  if (nums.length >= 2 && value.zoneLow != null && value.zoneHigh != null) {
    return (Number(value.zoneLow) + Number(value.zoneHigh)) / 2;
  }
  return nums[0] ?? fallback;
}

function normalizeTargets(targets) {
  if (Array.isArray(targets)) return targets.map(t => priceFrom(t)).filter(v => v != null);
  if (!targets || typeof targets !== 'object') return [];
  return ['tp1', 'tp2', 'tp3'].map(k => priceFrom(targets[k])).filter(v => v != null);
}


function copySignalExport(s) {
  const lines = [
    `OMNICEE ${s.symbol} ${s.action}`,
    `TF: ${s.timeframe || 'H1'} · Score: ${s.score ?? '—'}`,
    `Entry: ${s.entry ?? '—'} · SL: ${s.stopLoss ?? '—'} · TP1: ${s.targets?.[0] ?? '—'}`,
    s.targets?.[1] != null ? `TP2: ${s.targets[1]}` : null,
    `ID: ${s.id || '—'}`,
  ].filter(Boolean).join('\n');
  try {
    navigator.clipboard?.writeText(lines);
    return true;
  } catch (_) {
    return false;
  }
}

function normalizeSignal(s) {
  const action = normalizeDirection(s.action || s.direction);
  const agents = Array.isArray(s.agents || s.agentBreakdown) ? (s.agents || s.agentBreakdown) : [];
  const normalizedAgents = agents.map(a => ({ ...a, direction: normalizeDirection(a.direction) }));
  const agreeCount = s.agreeCount != null
    ? s.agreeCount
    : normalizedAgents.filter(a => a.direction === action).length;
  const score = signalScore(s);
  const currentPrice = Number(s.currentPrice ?? s.price);
  return {
    ...s,
    id: s.id || `${s.symbol || 'signal'}-${s.timestamp || Date.now()}`,
    action,
    score,
    currentPrice: Number.isFinite(currentPrice) ? currentPrice : null,
    entry: priceFrom(s.entry, Number.isFinite(currentPrice) ? currentPrice : null),
    stopLoss: priceFrom(s.stopLoss),
    targets: normalizeTargets(s.targets),
    gate: s.gate || { status: 'pending', checklist: {} },
    regime: s.regime || { regime: 'UNKNOWN' },
    risk: s.risk || { effectiveRisk: 0, maxLoss: 0, note: 'Awaiting risk evaluation' },
    agents: normalizedAgents,
    agreeCount,
    status: (action === 'BUY' || action === 'SELL') ? 'FIRE' : 'WAIT',
  };
}

const FEEDS = [
  { name: 'MT5',          kind: 'Exness broker', status: 'unknown', note: 'attach OmniceeEA' },
  { name: 'TradingView',  kind: 'OANDA / Binance quotes', status: 'unknown' },
  { name: 'Deriv',        kind: 'live ticks+OHLC', status: 'unknown' },
];

function fmtPrice(symbol, v) {
  if (v == null || !Number.isFinite(Number(v))) return '-';
  const d = DECIMALS[symbol] ?? 2;
  return Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
}
function fmtPct(v, digits = 2) {
  const n = Number(v);
  if (!Number.isFinite(n)) return '—';
  return `${n >= 0 ? '+' : ''}${n.toFixed(digits)}%`;
}
function timeAgo(ts) {
  const s = Math.floor((Date.now() - ts) / 1000);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h`;
}
function gradeFor(score) {
  if (score >= 90) return 'A+';
  if (score >= 80) return 'A';
  if (score >= 75) return 'B+';
  if (score >= 65) return 'B';
  return 'C';
}

function ThemeStyle() {
  return (
    <style>{`
      /* fonts loaded from index.html — avoid double-fetch */
      /* Lighter institutional dark — readable slate, not pure black */
      .omni-root {
        --void: #0B1A22; --panel: #112630; --panel2: #17323E;
        --border: #24434F; --borderBright: #37606E;
        --emerald: #56C7A8; --emeraldDim: #2F9C80;
        --gold: #E3B04B; --brass: #E3B04B; --coral: #EE7566; --blue: #7DA6D6;
        --cyan: #6FC4D4; --violet: #A99BD8;
        --text: #E9F0F2; --textDim: #A4BAC2; --textFaint: #7C97A1;
        --ring: #E3B04B;
        --space-1: 4px; --space-2: 8px; --space-3: 12px; --space-4: 16px;
        --glass: #112630;
        --glass2: #17323E;
        --glassBorder: #24434F;
        --inkOnAccent: #0B1A22;
        --r-panel: 12px; --r-chip: 999px; --r-ctl: 8px;
        background: var(--void); color: var(--text);
        font-family: 'Instrument Sans Variable', system-ui, sans-serif;
        font-size: 16px;
        line-height: 1.45;
        width: 100%;
        max-width: 100vw;
        min-height: 100%;
        min-height: 100dvh;
        height: 100%;
        display: flex;
        flex-direction: column;
        overflow-x: hidden;
        overflow-y: hidden;
        box-sizing: border-box;
        padding-left: env(safe-area-inset-left, 0px);
        padding-right: env(safe-area-inset-right, 0px);
        padding-top: env(safe-area-inset-top, 0px);
        color-scheme: dark;
      }
      .omni-root[data-theme="light"] {
        --void: #EDF2F4; --panel: #FFFFFF; --panel2: #F4F8F9;
        --border: #D3DEE2; --borderBright: #9DB2BA;
        --emerald: #17806A; --emeraldDim: #0F6552;
        --gold: #9C6F12; --brass: #9C6F12; --coral: #C23F31; --blue: #2F6FB0;
        --cyan: #1B7F93; --violet: #6B5BB0;
        --text: #0B1A22; --textDim: #3C525C; --textFaint: #5F7681;
        --ring: #9C6F12;
        --glass: #FFFFFF;
        --glass2: #F4F8F9;
        --glassBorder: #D3DEE2;
        --inkOnAccent: #FFFFFF;
        background: var(--void);
        color-scheme: light;
      }
      .omni-root .font-display { font-family: 'Newsreader Variable', Georgia, serif; letter-spacing: 0; font-weight: 500; }
      .omni-root .font-mono { font-family: 'Instrument Sans Variable', system-ui, sans-serif; font-variant-numeric: tabular-nums; }
      .omni-root .tabular-nums, .omni-root .dk-num { font-variant-numeric: tabular-nums; font-feature-settings: 'tnum' 1; }
      /* ui-ux-pro-max: accessible focus + reduced motion + mobile resilience */
      .omni-root button:focus-visible,
      .omni-root a:focus-visible,
      .omni-root input:focus-visible,
      .omni-root [tabindex]:focus-visible {
        outline: 2px solid var(--ring);
        outline-offset: 2px;
      }
      @media (prefers-reduced-motion: reduce) {
        .omni-root, .omni-root * {
          animation-duration: 0.01ms !important;
          transition-duration: 0.01ms !important;
        }
      }
      .omni-root input, .omni-root button, .omni-root select {
        touch-action: manipulation;
        -webkit-tap-highlight-color: transparent;
      }
      /* Prevent iOS zoom on focus — 16px minimum */
      @media (max-width: 640px) {
        .omni-root input, .omni-root select, .omni-root textarea { font-size: 16px !important; }
      }
      .omni-panel {
        background: var(--panel);
        border: 1px solid var(--border);
        border-radius: var(--r-panel);
        max-width: 100%;
        transition: border-color 180ms ease;
      }
      .omni-panel:hover { border-color: var(--borderBright); }
      .omni-panel2 {
        background: var(--panel2);
        border: 1px solid var(--border);
        border-radius: 10px;
        max-width: 100%;
      }
      .omni-topbar {
        background: var(--void);
        border-color: var(--border);
      }
      .omni-badge {
        display: inline-flex; align-items: center; gap: 4px;
        font-family: 'Instrument Sans Variable', system-ui, sans-serif; font-weight: 600;
        font-size: 11px; text-transform: none; letter-spacing: 0.01em;
        padding: 2px 9px; border-radius: 999px;
        border: 1px solid var(--border); background: var(--panel2);
      }
      .omni-badge-buy { color: var(--emerald); border-color: rgba(34,197,94,0.35); background: rgba(34,197,94,0.08); }
      .omni-badge-sell { color: var(--coral); border-color: rgba(239,68,68,0.35); background: rgba(239,68,68,0.08); }
      .omni-badge-wait { color: var(--textDim); }
      .omni-main { flex: 1 1 auto; min-height: 0; overflow-y: auto; overflow-x: hidden; -webkit-overflow-scrolling: touch; }
      .omni-scroll { -webkit-overflow-scrolling: touch; }
      .omni-scroll::-webkit-scrollbar { width: 4px; height: 4px; }
      .omni-scroll::-webkit-scrollbar-thumb { background: var(--borderBright); border-radius: 3px; }
      .omni-scroll::-webkit-scrollbar-track { background: transparent; }
      @keyframes omni-pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.35; } }
      .omni-pulse { animation: omni-pulse 1.8s ease-in-out infinite; }
      @keyframes omni-flash-up { 0% { background: rgba(31,227,168,0.35); } 100% { background: transparent; } }
      @keyframes omni-flash-down { 0% { background: rgba(255,84,112,0.35); } 100% { background: transparent; } }
      .omni-flash-up { animation: omni-flash-up 0.7s ease-out; }
      .omni-flash-down { animation: omni-flash-down 0.7s ease-out; }
      .omni-tab-active { box-shadow: inset 0 2px 0 var(--emerald); background: var(--panel2); }
      .omni-ticker-wrap { height: 30px; max-width: 100%; overflow: hidden; flex-shrink: 0; }
      .omni-ticker-track { animation: omni-ticker 28s linear infinite; width: max-content; }
      .omni-ticker-wrap:hover .omni-ticker-track,
      .omni-ticker-wrap:active .omni-ticker-track { animation-play-state: paused; }
      @keyframes omni-ticker { from { transform: translateX(0); } to { transform: translateX(-50%); } }
      .omni-cmd::placeholder { color: var(--textFaint); }
      .omni-row:hover { background: rgba(255,255,255,0.02); }
      .omni-nav {
        display: flex !important;
        flex-direction: row !important;
        align-items: stretch;
        justify-content: space-between;
        gap: 2px;
        padding: 4px 6px max(4px, env(safe-area-inset-bottom, 0px));
        width: 100%;
        box-sizing: border-box;
      }
      .omni-nav-btn {
        flex: 1 1 0;
        min-width: 0;
        min-height: 52px;
        padding: 6px 2px;
        border-radius: 10px;
        -webkit-tap-highlight-color: transparent;
      }
      .omni-nav-btn span {
        max-width: 100%;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .omni-nav-OLD {
        flex-shrink: 0;
        display: flex;
        width: 100%;
        border-top: 1px solid var(--glassBorder);
        background: var(--glass);
        backdrop-filter: blur(20px) saturate(1.3);
        -webkit-backdrop-filter: blur(20px) saturate(1.3);
        padding-bottom: env(safe-area-inset-bottom, 0px);
        min-height: 56px;
      }
      .omni-nav button {
        flex: 1 1 0;
        min-width: 0;
        min-height: 52px;
        padding: 6px 2px 8px;
        -webkit-tap-highlight-color: transparent;
        touch-action: manipulation;
      }
      .omni-nav button:active {
        background: var(--panel2) !important;
      }
      /* Press feedback for rows / chips (mobile has no hover) */
      .omni-row:active,
      .omni-chip:active {
        background: rgba(255,255,255,0.06) !important;
      }
      .omni-chip {
        -webkit-tap-highlight-color: transparent;
        touch-action: manipulation;
        user-select: none;
      }
      /* Fluid chart: fills parent, scales with viewport */
      .omni-chart-shell {
        display: flex;
        flex-direction: column;
        width: 100%;
        min-width: 0;
        min-height: 0;
      }
      .omni-chart-canvas-wrap {
        position: relative;
        width: 100%;
        min-width: 0;
        flex: 1 1 auto;
        min-height: clamp(180px, 36vh, 480px);
        height: clamp(180px, 36vh, 480px);
      }
      /* Dense desktop grids → horizontal scroll on narrow viewports so nothing is clipped */
      .omni-table-scroll {
        width: 100%;
        overflow-x: auto;
        -webkit-overflow-scrolling: touch;
        overscroll-behavior-x: contain;
      }
      .omni-table-scroll > .omni-table-grid {
        min-width: 640px; /* keeps columns readable; parent scrolls */
      }
      @media (max-width: 480px) {
        .omni-hide-xs { display: none !important; }
        .omni-panel { border-radius: 8px; }
        /* Prefer slightly larger interactive type on phones */
        .omni-nav span { font-size: 10px !important; letter-spacing: 0.04em; }
        .omni-chip { font-size: 11px !important; padding: 8px 12px !important; min-height: 44px; gap: 8px; }
        /* Mobile-first: chart must be tall enough to read — was too short (32vh) */
        .omni-chart-canvas-wrap {
          min-height: clamp(240px, 48vh, 520px);
          height: clamp(240px, 48vh, 520px);
        }
        /* Larger row hit targets on phone */
        .omni-row { min-height: 44px; }
        /* Signal cards alternative (used when we switch layout) */
        .omni-signal-card {
          display: flex;
          flex-direction: column;
          gap: 6px;
          padding: 12px;
          border-bottom: 1px solid var(--border);
        }
      }
      @media (max-width: 380px) {
        .omni-nav span { font-size: 9px !important; }
      }
      /* Prefer reduced motion when user requests it (ui-ux-pro-max) */
      @media (prefers-reduced-motion: reduce) {
        .omni-pulse, .omni-ticker-track, .omni-flash-up, .omni-flash-down {
          animation: none !important;
        }
      }
      /* Focus + pointer affordances — never remove focus rings */
      .omni-root button:focus-visible,
      .omni-root a:focus-visible,
      .omni-root input:focus-visible,
      .omni-root [tabindex]:focus-visible {
        outline: 2px solid var(--ring);
        outline-offset: 2px;
      }
      .omni-root button:not(:disabled),
      .omni-root a,
      .omni-root .omni-chip,
      .omni-root .omni-row {
        cursor: pointer;
      }
      .omni-root button:disabled { cursor: not-allowed; }
      /* Stable skeleton for loading panels — avoids blank/freeze perception */
      @keyframes omni-skeleton {
        0% { background-position: 100% 0; }
        100% { background-position: -100% 0; }
      }
      .omni-skeleton {
        background: linear-gradient(90deg, var(--panel2) 25%, var(--border) 50%, var(--panel2) 75%);
        background-size: 200% 100%;
        animation: omni-skeleton 1.4s ease-in-out infinite;
        border-radius: 6px;
      }
      @media (prefers-reduced-motion: reduce) {
        .omni-skeleton { animation: none; background: var(--panel2); }
      }
      /* When full chart is open, hide ticker + top bar so symbols/TF are not covered */
      body.omni-chart-expanded .omni-topbar,
      body.omni-chart-expanded .omni-ticker-wrap,
      body.omni-chart-expanded .omni-nav {
        display: none !important;
      }
      .omni-chart-shell.is-expanded {
        display: flex;
        flex-direction: column;
        width: 100%;
        height: 100%;
        max-height: 100dvh;
        z-index: 9999 !important;
      }
      .omni-chart-shell.is-expanded .omni-chart-canvas-wrap {
        flex: 1 1 auto;
        min-height: 0;
        height: auto;
      }
      .omni-chart-canvas {
        position: absolute;
        inset: 0;
        width: 100%;
        height: 100%;
      }
      .omni-home-grid {
        display: grid;
        width: 100%;
        gap: 0.75rem;
        grid-template-columns: 1fr;
      }
      @media (min-width: 720px) {
        .omni-home-grid {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
      }
      @media (min-width: 1100px) {
        .omni-home-grid {
          grid-template-columns: repeat(4, minmax(0, 1fr));
        }
      }
      /* —— Charts: fit every screen (phone → laptop → desktop) —— */
      .omni-root.is-charts {
        height: 100dvh;
        max-height: 100dvh;
        overflow: hidden;
      }
      .omni-root.is-charts .omni-main {
        flex: 1 1 auto;
        min-height: 0;
        overflow: hidden;
        display: flex;
        flex-direction: column;
        padding: 0;
      }
      .omni-charts-grid {
        display: flex;
        flex-direction: column;
        gap: 6px;
        flex: 1 1 auto;
        min-height: 0;
        height: 100%;
        width: 100%;
        max-width: 100%;
        box-sizing: border-box;
        padding: 6px;
        padding-bottom: max(6px, env(safe-area-inset-bottom, 0px));
        overflow: hidden;
      }
      .omni-charts-toolbar {
        flex: 0 0 auto;
        display: flex;
        align-items: center;
        gap: 6px;
        padding: 8px 10px;
        min-height: 48px;
      }
      .omni-charts-active {
        flex: 1 1 auto;
        min-width: 0;
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        justify-content: center;
        gap: 4px 10px;
        text-align: center;
      }
      .omni-charts-active-sym {
        font-family: ui-monospace, monospace;
        font-size: clamp(13px, 2.8vw, 16px);
        font-weight: 800;
        letter-spacing: 0.02em;
        color: var(--text);
      }
      .omni-charts-active-px {
        font-family: ui-monospace, monospace;
        font-size: clamp(12px, 2.4vw, 14px);
        font-weight: 600;
      }
      .omni-charts-active-src { display: none !important; }
      .omni-px-bid { color: var(--coral); }
      .omni-px-ask { color: var(--emerald); }
      .omni-px-mid { color: var(--textDim); }
      .omni-px-sep { color: var(--textFaint); margin: 0 2px; }
      .omni-px-wait { color: var(--textFaint); font-weight: 500; }
      .omni-charts-quote-strip {
        flex: 0 0 auto;
        display: flex;
        gap: 8px;
        overflow-x: auto;
        overflow-y: hidden;
        -webkit-overflow-scrolling: touch;
        scroll-snap-type: x mandatory;
        padding: 2px 2px 4px;
        scrollbar-width: none;
      }
      .omni-charts-quote-strip::-webkit-scrollbar { display: none; }
      .omni-sym-card {
        flex: 0 0 auto;
        scroll-snap-align: center;
        min-width: 96px;
        min-height: 52px;
        padding: 8px 10px;
        border-radius: 12px;
        text-align: left;
        border: 1px solid var(--glassBorder);
        background: var(--panel2);
        color: var(--text);
        -webkit-tap-highlight-color: transparent;
        touch-action: manipulation;
        cursor: pointer;
      }
      .omni-sym-card.is-on {
        border-color: var(--emerald);
        box-shadow: 0 0 0 1px var(--emerald);
      }
      .omni-sym-card-src { display: none !important; }
      .omni-sym-card-px {
        font-family: ui-monospace, monospace;
        font-size: 11px;
        margin-top: 2px;
      }
      /* Chart stage fills remaining height */
      .omni-charts-stage {
        flex: 1 1 auto;
        min-height: 0;
        position: relative;
        overflow: hidden;
        display: flex;
        flex-direction: column;
        padding: 0 !important;
        background: var(--glass);
        border: 1px solid var(--glassBorder);
        border-radius: 14px;
      }
      .omni-tv-host {
        flex: 1 1 auto;
        width: 100%;
        height: 100%;
        min-height: 0;
        position: relative;
        border-radius: 14px;
        overflow: hidden;
      }
      .omni-tv-host iframe,
      .omni-tv-host > div,
      .omni-tv-host .tradingview-widget-container {
        width: 100% !important;
        height: 100% !important;
        min-height: 100% !important;
      }
      .omni-chart-hud {
        position: absolute;
        left: 8px;
        bottom: 8px;
        z-index: 6;
        max-width: min(280px, calc(100% - 16px));
        pointer-events: none;
        background: rgba(15, 23, 42, 0.88);
        border: 1px solid var(--glassBorder);
        backdrop-filter: blur(12px);
        -webkit-backdrop-filter: blur(12px);
        border-radius: 12px;
        padding: 8px 10px;
        box-shadow: 0 8px 24px rgba(0,0,0,0.25);
      }
      .omni-chart-hud-row {
        display: flex;
        align-items: center;
        gap: 6px;
        font-family: ui-monospace, monospace;
        font-size: 12px;
      }
      .omni-chart-hud-act { font-weight: 800; }
      .omni-chart-hud-score { margin-left: auto; color: var(--gold); font-weight: 700; }
      .omni-chart-hud-levels,
      .omni-chart-hud-meta {
        font-family: ui-monospace, monospace;
        font-size: 10px;
        color: var(--textDim);
        margin-top: 4px;
      }
      .omni-chart-hud-meta { color: var(--textFaint); font-size: 9px; }
      .omni-charts-rail {
        flex: 0 0 auto;
        max-height: min(26vh, 220px);
        min-height: 0;
        display: flex;
        flex-direction: column;
        padding: 0 !important;
        overflow: hidden;
      }
      .omni-charts-grid.is-rail-collapsed .omni-charts-rail {
        max-height: none;
      }
      .omni-charts-grid.is-rail-collapsed .omni-charts-rail-body {
        display: none;
      }
      .omni-charts-rail-head {
        flex: 0 0 auto;
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        padding: 8px 10px;
        min-height: 40px;
      }
      .omni-charts-rail-count {
        font-family: ui-monospace, monospace;
        font-size: 11px;
        color: var(--gold);
      }
      .omni-charts-rail-body {
        flex: 1 1 auto;
        min-height: 0;
        overflow-x: auto;
        overflow-y: auto;
        -webkit-overflow-scrolling: touch;
        display: flex;
        gap: 8px;
        padding: 0 8px 8px;
      }
      .omni-charts-rail-hint {
        font-size: 9px;
        color: var(--textFaint);
        text-transform: none;
        letter-spacing: 0;
        font-weight: 500;
      }
      .omni-sym-nav {
        flex: 0 0 auto;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 44px;
        height: 44px;
        border-radius: 12px;
        border: 1px solid var(--glassBorder);
        background: var(--panel2);
        color: var(--text);
        -webkit-tap-highlight-color: transparent;
        touch-action: manipulation;
        cursor: pointer;
      }
      .omni-sym-nav:active { background: rgba(34, 197, 94, 0.15); color: var(--emerald); }
      .omni-chart-expand-btn {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        min-height: 44px;
        min-width: 44px;
        padding: 0 12px;
        border-radius: 12px;
        border: 1px solid var(--glassBorder);
        background: var(--panel2);
        color: var(--text);
        font-size: 12px;
        flex-shrink: 0;
        cursor: pointer;
        -webkit-tap-highlight-color: transparent;
      }
      .omni-gesture-edge {
        position: absolute;
        top: 0;
        bottom: 0;
        width: 24px;
        z-index: 8;
        touch-action: none;
      }
      .omni-gesture-edge--left { left: 0; }
      .omni-gesture-edge--right { right: 0; }
      /* Fullscreen expand — every device */
      .omni-charts-grid.is-chart-expanded {
        position: fixed !important;
        inset: 0 !important;
        z-index: 9999 !important;
        width: 100vw !important;
        height: 100dvh !important;
        max-height: 100dvh !important;
        margin: 0 !important;
        padding: max(6px, env(safe-area-inset-top, 6px)) 8px max(6px, env(safe-area-inset-bottom, 6px)) !important;
        background: var(--void, #0b0f14);
        display: flex !important;
        flex-direction: column !important;
        grid-template-columns: none !important;
        grid-template-rows: none !important;
      }
      .omni-charts-grid.is-chart-expanded .omni-charts-quote-strip,
      .omni-charts-grid.is-chart-expanded .omni-charts-rail {
        display: none !important;
      }
      .omni-charts-grid.is-chart-expanded .omni-charts-stage {
        flex: 1 1 auto !important;
        min-height: 0 !important;
        height: auto !important;
        border-radius: 10px;
      }
      .omni-charts-grid.is-chart-expanded .omni-tv-host {
        min-height: 0 !important;
        height: 100% !important;
      }
      body.omni-chart-expanded-lock {
        overflow: hidden !important;
        touch-action: none;
      }
      /* Phone / small tablet — tall chart */
      @media (max-width: 899px) {
        .omni-charts-grid {
          min-height: 0;
          height: 100%;
        }
        .omni-charts-stage {
          flex: 1 1 auto;
          min-height: min(52vh, 480px);
        }
        .omni-charts-rail {
          max-height: min(24vh, 200px);
        }
      }
      /* Laptop / desktop */
      @media (min-width: 900px) {
        .omni-charts-grid {
          display: grid;
          grid-template-columns: minmax(0, 1fr) minmax(240px, 280px);
          grid-template-rows: auto auto minmax(0, 1fr);
          gap: 8px;
          padding: 10px;
          height: 100%;
          min-height: 0;
        }
        .omni-charts-toolbar { grid-column: 1 / -1; grid-row: 1; }
        .omni-charts-quote-strip { grid-column: 1 / -1; grid-row: 2; }
        .omni-charts-stage {
          grid-column: 1;
          grid-row: 3;
          min-height: 0;
          height: 100%;
        }
        .omni-charts-rail {
          grid-column: 2;
          grid-row: 3;
          max-height: none;
          height: 100%;
          min-height: 0;
        }
        .omni-charts-rail-body {
          flex-direction: column;
          overflow-x: hidden;
          overflow-y: auto;
          scroll-snap-type: none;
          flex: 1 1 auto;
        }
        .omni-sig-card {
          min-width: 0;
          max-width: none;
          width: 100%;
          min-height: 0;
        }
        .omni-gesture-edge { display: none; }
        .omni-tv-host { min-height: 0; }
        .omni-chart-hud { bottom: 12px; max-width: min(340px, calc(100% - 24px)); }
      }
      /* Wide desktop */
      @media (min-width: 1280px) {
        .omni-charts-grid {
          grid-template-columns: minmax(0, 1fr) minmax(280px, 320px);
          gap: 12px;
          padding: 12px 16px;
          max-width: 1600px;
          margin: 0 auto;
        }
        .omni-charts-active-sym { font-size: 16px; }
        .omni-charts-active-px { font-size: 14px; }
      }
      /* Ultra-wide */
      @media (min-width: 1600px) {
        .omni-charts-grid {
          max-width: 1800px;
          grid-template-columns: minmax(0, 1fr) 340px;
        }
      }
      /* Landscape phone — give chart more width, less rail */
      @media (max-width: 899px) and (orientation: landscape) {
        .omni-charts-grid {
          display: grid;
          grid-template-columns: minmax(0, 1fr) minmax(160px, 200px);
          grid-template-rows: auto minmax(0, 1fr);
          gap: 6px;
        }
        .omni-charts-toolbar { grid-column: 1 / -1; grid-row: 1; }
        .omni-charts-quote-strip { display: none; }
        .omni-charts-stage { grid-column: 1; grid-row: 2; min-height: 0; }
        .omni-charts-rail { grid-column: 2; grid-row: 2; max-height: none; height: 100%; }
      }

      .omni-signals-list {
        display: grid;
        grid-template-columns: 1fr;
        gap: 8px;
      }
      @media (min-width: 900px) {
        .omni-signals-list {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
      }
      .omni-analysis-grid {
        display: grid;
        grid-template-columns: 1fr;
        gap: 8px;
      }
      @media (min-width: 720px) {
        .omni-analysis-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      }
      @media (min-width: 1100px) {
        .omni-analysis-grid { grid-template-columns: repeat(4, minmax(0, 1fr)); }
      }
      .omni-heat-grid {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 8px;
      }
      @media (min-width: 720px) {
        .omni-heat-grid { grid-template-columns: repeat(4, minmax(0, 1fr)); }
      }
      .omni-sr-only {
        position: absolute;
        width: 1px; height: 1px;
        padding: 0; margin: -1px;
        overflow: hidden; clip: rect(0,0,0,0);
        white-space: nowrap; border: 0;
      }
      .omni-root[data-theme="light"] .omni-row:hover { background: rgba(15, 23, 42, 0.04); }
      .omni-root[data-theme="light"] .omni-row:active,
      .omni-root[data-theme="light"] .omni-chip:active { background: rgba(15, 23, 42, 0.08) !important; }
      .omni-root[data-theme="light"] .omni-panel {
        box-shadow: 0 4px 20px rgba(15, 23, 42, 0.06), inset 0 1px 0 rgba(255,255,255,0.8);
      }
      .omni-quote-card {
        text-align: left;
        width: 100%;
        min-height: 44px;
      }
      .omni-quote-card:focus-visible {
        outline: 2px solid var(--ring);
        outline-offset: 2px;
      }
      /* MOBILE-FIRST full chart — overlay above chrome (phone primary) */
      .omni-charts-grid.is-chart-expanded {
        position: fixed !important;
        top: 0 !important;
        left: 0 !important;
        right: 0 !important;
        bottom: 0 !important;
        z-index: 9999 !important;
        width: 100vw !important;
        max-width: 100vw !important;
        height: 100dvh !important;
        min-height: 100dvh !important;
        margin: 0 !important;
        padding: 0 !important;
        gap: 0 !important;
        display: flex !important;
        flex-direction: column !important;
        grid-template-columns: none !important;
        grid-template-rows: none !important;
        background: var(--void, #0b1220) !important;
        padding-top: env(safe-area-inset-top, 0px) !important;
        padding-bottom: env(safe-area-inset-bottom, 0px) !important;
      }
      .omni-charts-grid.is-chart-expanded .omni-charts-quote-strip,
      .omni-charts-grid.is-chart-expanded .omni-charts-rail {
        display: none !important;
      }
      .omni-charts-grid.is-chart-expanded .omni-charts-toolbar {
        flex: 0 0 auto !important;
        width: 100% !important;
        border-radius: 0 !important;
        border: none !important;
        border-bottom: 1px solid var(--glassBorder) !important;
      }
      .omni-charts-grid.is-chart-expanded .omni-charts-stage {
        flex: 1 1 auto !important;
        width: 100% !important;
        min-height: 0 !important;
        height: auto !important;
        border-radius: 0 !important;
        border: none !important;
        display: flex !important;
        flex-direction: column !important;
      }
      .omni-charts-grid.is-chart-expanded .omni-tv-host {
        flex: 1 1 auto !important;
        min-height: 0 !important;
        height: 100% !important;
        border-radius: 0 !important;
      }
      .omni-chart-fab {
        position: absolute;
        z-index: 20;
        right: max(12px, env(safe-area-inset-right, 0px));
        bottom: max(14px, env(safe-area-inset-bottom, 0px));
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 8px;
        min-height: 48px;
        min-width: 48px;
        padding: 12px 16px;
        border-radius: 999px;
        border: 1px solid var(--glassBorder);
        background: rgba(15, 23, 42, 0.92);
        color: var(--text);
        font-family: inherit;
        font-size: 13px;
        font-weight: 700;
        box-shadow: 0 8px 28px rgba(0,0,0,0.45);
        -webkit-tap-highlight-color: transparent;
        touch-action: manipulation;
        cursor: pointer;
      }
      .omni-chart-fab.is-exit {
        background: rgba(34, 197, 94, 0.95);
        color: #0b1220;
        border-color: transparent;
        bottom: auto;
        top: max(10px, env(safe-area-inset-top, 0px));
        right: max(10px, env(safe-area-inset-right, 0px));
      }
      .omni-chart-expand-btn {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 6px;
        font-family: inherit;
        font-size: 12px;
        font-weight: 700;
        padding: 10px 14px;
        min-height: 44px;
        min-width: 44px;
        border-radius: 999px;
        border: 1px solid var(--glassBorder);
        background: var(--panel2);
        color: var(--text);
        cursor: pointer;
        flex-shrink: 0;
        -webkit-tap-highlight-color: transparent;
        touch-action: manipulation;
      }
      .omni-chart-expand-btn:hover {
        border-color: var(--emerald);
        color: var(--emerald);
      }
      .omni-chart-expand-btn.is-exit {
        background: rgba(34, 197, 94, 0.18);
        border-color: var(--emerald);
        color: var(--emerald);
      }
      body.omni-chart-expanded,
      body.omni-chart-expanded-lock {
        overflow: hidden !important;
        touch-action: none;
        overscroll-behavior: none;
      }
      body.omni-chart-expanded .omni-topbar,
      body.omni-chart-expanded .omni-ticker-wrap,
      body.omni-chart-expanded .omni-nav {
        display: none !important;
        pointer-events: none !important;
      }

      /* ── shell: calm navigation, left rail on desktop ─────────────────── */
      .omni-nav-btn span {
        font-family: 'Instrument Sans Variable', system-ui, sans-serif !important;
        text-transform: none !important; letter-spacing: 0 !important;
        font-size: 11.5px !important; font-weight: 600; line-height: 1.1 !important;
      }
      .omni-nav-btn[aria-current="page"] { color: var(--text) !important; background: var(--panel2) !important; border-top-color: var(--brass) !important; }
      .omni-nav-btn[aria-current="page"] svg { color: var(--brass); }
      .omni-nav-btn:not([aria-current="page"]) { color: var(--textDim) !important; }
      .omni-nav-btn:not([aria-current="page"]):hover { background: color-mix(in srgb, var(--panel2) 60%, transparent) !important; color: var(--text) !important; }
      @media (min-width: 1024px) {
        .omni-root { padding-left: calc(96px + env(safe-area-inset-left, 0px)); }
        .omni-nav {
          position: fixed !important; top: 0; left: 0; bottom: 0; width: 96px;
          flex-direction: column !important; justify-content: flex-start !important; gap: 6px !important;
          padding: 20px 10px !important; background: var(--void);
          border-right: 1px solid var(--border); z-index: 20;
        }
        .omni-nav-btn { flex: 0 0 auto !important; width: 100%; min-height: 66px !important; border-radius: 12px !important; gap: 6px !important; }
        .omni-nav-btn[aria-current="page"] { border-top-color: transparent !important; box-shadow: inset 3px 0 0 var(--brass); }
        .omni-ticker-wrap { display: none; }
      }

      /* ── older screens: keep their layout, calm the typography ─────────── */
      .omni-root .uppercase { text-transform: none !important; }
      .omni-root .tracking-wider, .omni-root .tracking-wide, .omni-root .tracking-widest { letter-spacing: 0.01em !important; }
      .omni-root .font-mono { letter-spacing: 0; }
      .omni-root [class*="text-[9px]"], .omni-root [class*="text-[10px]"] { font-size: 11.5px !important; }
    `}</style>
  );
}

function Pill({ children, tone = 'neutral' }) {
  const map = {
    neutral: { color: 'var(--textDim)', bg: 'rgba(139,155,176,0.12)' },
    up: { color: 'var(--emerald)', bg: 'rgba(31,227,168,0.12)' },
    down: { color: 'var(--coral)', bg: 'rgba(255,84,112,0.12)' },
    warn: { color: 'var(--gold)', bg: 'rgba(240,180,41,0.12)' },
    info: { color: 'var(--blue)', bg: 'rgba(94,168,255,0.12)' },
  };
  const s = map[tone] || map.neutral;
  return (
    <span className="font-mono text-[10px] px-2 py-0.5 rounded uppercase tracking-wider"
      style={{ color: s.color, background: s.bg }}>
      {children}
    </span>
  );
}

function SectionHeader({ icon: Icon, title, sub }) {
  return (
    <div className="flex items-center gap-2 mb-3">
      <Icon size={16} style={{ color: 'var(--textFaint)' }} />
      <h2 className="font-display text-[20px]" style={{ color: 'var(--text)' }}>{title}</h2>
      {sub && <span className="text-[12.5px]" style={{ color: 'var(--textFaint)' }}>{sub}</span>}
    </div>
  );
}

/* Shown wherever a panel's real data hasn't arrived yet — replaces every
   demo/simulated fallback that used to sit here instead. */
function WaitingForBackend({ height = 140, label = 'Loading live data…' }) {
  const h = height === 'auto' ? 140 : Number(height) || 140;
  return (
    <div
      className="flex flex-col justify-center gap-3 px-3 py-3 font-mono text-[11px]"
      role="status"
      aria-busy="true"
      aria-live="polite"
      style={{ minHeight: h, height: height === 'auto' ? undefined : h, color: 'var(--textDim)', background: 'var(--panel2)', borderRadius: 8, border: '1px dashed var(--border)' }}
    >
      <div className="flex items-center gap-2" style={{ color: 'var(--emerald)' }}>
        <Circle size={7} fill="currentColor" className="omni-pulse" />
        <span className="uppercase tracking-wider text-[10px]">OMNICEE</span>
        <span style={{ color: 'var(--text)' }}>{label}</span>
      </div>
      <div className="flex flex-col gap-2" aria-hidden="true">
        <div className="omni-skeleton" style={{ height: 10, width: '88%' }} />
        <div className="omni-skeleton" style={{ height: 10, width: '64%' }} />
        <div className="omni-skeleton" style={{ height: 10, width: '76%' }} />
      </div>
      <div className="text-[10px]" style={{ color: 'var(--textFaint)' }}>Desk stays open — data fills in as feeds connect</div>
    </div>
  );
}

function StatCard({ label, value, delta, icon: Icon, accent = 'var(--emerald)' }) {
  return (
    <div className="omni-panel p-3 flex-1 min-w-[130px]">
      <div className="flex items-center justify-between mb-2">
        <span className="font-mono text-[10px] uppercase tracking-wider" style={{ color: 'var(--textFaint)' }}>{label}</span>
        {Icon && <Icon size={13} style={{ color: accent }} />}
      </div>
      <div className="font-mono text-xl font-semibold" style={{ color: 'var(--text)' }}>{value}</div>
      {delta != null && (
        <div className="font-mono text-[11px] mt-1" style={{ color: delta >= 0 ? 'var(--emerald)' : 'var(--coral)' }}>
          {fmtPct(delta)}
        </div>
      )}
    </div>
  );
}

/* Demo/simulated data generation has been removed entirely, per explicit
   request — the app no longer fabricates signals, audit entries, prices,
   or any other numbers. When the backend isn't reachable, every panel
   shows a plain "waiting for backend" state instead. */

/* ── Live-data seam ─────────────────────────────────────────────────────
   Point API_BASE at a deployed OMNICEE backend (e.g. your Render URL) and
   users sign in with email OTP; the session token authenticates REST and
   Socket.IO. No static token is shipped in the browser bundle. Left as-is, requests
   go nowhere, the one-time /health probe below fails, and the UI falls
   back to a clearly-labeled on-screen simulation instead of a blank page.
   This uses plain fetch()/polling rather than socket.io-client so the
   exact same file works unmodified in this sandboxed preview (which can't
   load unlisted npm packages) and in the real Vite build; src/lib/api.js
   in the companion project adds true real-time push via socket.io-client
   on top of this once you're running it for real. */
const API_BASE = (import.meta.env.VITE_API_BASE || '').replace(/\/$/, '');


const SESSION_KEY = 'omnicee_session_v1';
const OMNI_CACHE_KEY = 'omnicee_desk_cache_v1';
function loadDeskCache() {
  try {
    const raw = localStorage.getItem(OMNI_CACHE_KEY);
    if (!raw) return null;
    const c = JSON.parse(raw);
    if (!c || typeof c !== 'object') return null;
    return c;
  } catch (_) { return null; }
}
function saveDeskCache(partial) {
  try {
    const prev = loadDeskCache() || {};
    const next = { ...prev, ...partial, savedAt: Date.now() };
    localStorage.setItem(OMNI_CACHE_KEY, JSON.stringify(next));
  } catch (_) {}
}


function getSession() {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const s = JSON.parse(raw);
    if (!s?.token || !s?.email) return null;
    if (s.expiresAt && Date.parse(s.expiresAt) < Date.now()) {
      localStorage.removeItem(SESSION_KEY);
      return null;
    }
    return s;
  } catch (_) { return null; }
}

function setSession(s) {
  if (!s) localStorage.removeItem(SESSION_KEY);
  else localStorage.setItem(SESSION_KEY, JSON.stringify(s));
}

function authHeaders() {
  const h = { 'Content-Type': 'application/json' };
  const session = getSession();
  if (session?.token) {
    h['Authorization'] = `Bearer ${session.token}`;
    h['x-session-token'] = session.token;
  }
  return h;
}


/** Browser fetch for Forex Factory — Render's IP is often rate-limited (429). */
async function fetchCalendarFromBrowser() {
  const url = 'https://nfs.faireconomy.media/ff_calendar_thisweek.json';
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 15000);
  try {
    const res = await fetch(url, { signal: ctrl.signal, cache: 'no-store' });
    if (!res.ok) throw new Error(`FF HTTP ${res.status}`);
    const rows = await res.json();
    if (!Array.isArray(rows)) return [];
    const now = Date.now();
    const COUNTRY = {
      USD: 'USD', US: 'USD', EUR: 'EUR', EU: 'EUR', GBP: 'GBP', UK: 'GBP',
      JPY: 'JPY', JP: 'JPY', AUD: 'AUD', CAD: 'CAD', NZD: 'NZD', CHF: 'CHF', CNY: 'CNY',
    };
    return rows.map((e) => {
      const time = e.date ? new Date(e.date).getTime() : NaN;
      const country = e.country || '';
      return {
        name: e.title || 'Event',
        currency: COUNTRY[country] || COUNTRY[String(country).toUpperCase()] || (country.length === 3 ? country : 'USD'),
        time,
        impact: e.impact || null,
        forecast: e.forecast || null,
        previous: e.previous || null,
        source: 'forex-factory-browser',
        hoursAway: Number.isFinite(time) ? Math.round((time - now) / 3600000 * 10) / 10 : null,
      };
    }).filter((e) => e.name && Number.isFinite(e.time) && e.time >= now - 12 * 3600000)
      .sort((a, b) => {
        const rank = (i) => {
          const x = String(i || '').toLowerCase();
          if (x === 'high') return 0;
          if (x === 'medium') return 1;
          return 2;
        };
        return rank(a.impact) - rank(b.impact) || a.time - b.time;
      })
      .slice(0, 80);
  } finally {
    clearTimeout(timer);
  }
}

/** Ask the server whether the saved session is still valid.
 *  true = valid, false = definitely invalid/expired, null = could not tell
 *  (server busy, DB down, offline) -> keep the session and retry later.
 *  Concurrent callers share one request (the dashboard polls ~20 endpoints). */
let _confirmInflight = null;
function confirmSession() {
  if (_confirmInflight) return _confirmInflight;
  const token = getSession()?.token;
  if (!token) return Promise.resolve(false);
  _confirmInflight = (async () => {
    try {
      const res = await fetch(`${API_BASE}/api/auth/me?token=${encodeURIComponent(token)}`, { cache: 'no-store' });
      if (res.status === 503 || res.status >= 500) return null;
      if (!res.ok) return null;
      const j = await res.json();
      return j?.ok === true ? true : (j?.retryable ? null : false);
    } catch (_) {
      return null;
    } finally {
      setTimeout(() => { _confirmInflight = null; }, 2000);
    }
  })();
  return _confirmInflight;
}

async function omniFetch(path, timeoutMs = 12000, options = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(API_BASE + path, {
      method: options.method || 'GET',
      headers: authHeaders(),
      body: options.body ? JSON.stringify(options.body) : undefined,
      signal: ctrl.signal,
      cache: 'no-store',
    });
    if (res.status === 401) {
      // A single 401 is NOT proof the session is dead (a DB blip or a route-level
      // rejection looked identical and bounced people back to the login page).
      // Ask the server directly; only a definite "no" signs the user out.
      const valid = await confirmSession();
      if (valid === false) {
        try { setSession(null); } catch (_) {}
        try { window.dispatchEvent(new CustomEvent('omnicee:auth-required')); } catch (_) {}
        const err = new Error('AUTH_REQUIRED');
        err.code = 'AUTH_REQUIRED';
        throw err;
      }
      const err = new Error('503 session check pending, retrying');
      err.soft = true;
      throw err;
    }
    if (res.status === 503) {
      const err = new Error('503 service temporarily unavailable');
      err.soft = true;
      throw err;
    }
    if (!res.ok) throw await errorForResponse(res); // 409/429 stay `soft`, as before
    return await res.json();
  } finally {
    clearTimeout(timer);
  }
}

/** Unauthenticated reachability probe — never attach session headers. */
async function probeBackend(timeoutMs = 6000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(API_BASE + '/health', {
      method: 'GET',
      signal: ctrl.signal,
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    });
    if (!res.ok) throw new Error(`health ${res.status}`);
    // Accept JSON or plain text — do not hang on parse errors
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('json')) return res.json().catch(() => ({ ok: true }));
    return { ok: true };
  } finally {
    clearTimeout(timer);
  }
}

// Server auth errors are terse machine strings; show the person what to do next.
const AUTH_ERROR_COPY = [
  [/^cooldown$/i, 'Please wait about 30 seconds before requesting another code.'],
  [/daily limit/i, 'Too many codes requested today for this email. Try again tomorrow.'],
  [/hourly limit/i, 'Too many sign-in attempts from this network. Try again in an hour.'],
  [/code expired/i, 'That code has expired. Go back and request a new one.'],
  [/too many attempts/i, 'Too many wrong attempts. Go back and request a new code.'],
  [/no code requested/i, 'No code is pending for this email. Go back and request one.'],
  [/wrong code/i, 'That code is not correct. Check the latest email and try again.'],
  [/invalid email/i, 'Enter a valid email address.'],
  [/invalid input/i, 'Enter the 6-digit code from your email.'],
];
function friendlyAuthError(raw) {
  const text = String(raw || '');
  const hit = AUTH_ERROR_COPY.find(([re]) => re.test(text));
  return hit ? hit[1] : text;
}

function LoginGate({ onAuthed, theme, onToggleTheme }) {
  const [email, setEmail] = useState('');
  const [code, setCode] = useState('');
  const [step, setStep] = useState('email');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  const requestCode = async () => {
    setBusy(true); setErr(''); setMsg('');
    try {
      const body = { email: email.trim() };
      const r = await fetch(API_BASE + '/api/auth/email/request', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || !data.ok) {
        const raw = data.error || `Could not send code (HTTP ${r.status})`;
        if (/email delivery failed/i.test(raw)) {
          throw new Error(
            'Email delivery failed. Brevo rejected the send - check that the Brevo API key has SMTP permission and that the account is within its sending limits. You can also enable ALLOW_DEV_OTP for on-screen codes.'
          );
        }
        if (/Email not configured/i.test(raw)) {
          throw new Error(
            'Email provider rejected this address. Verify EMAIL_FROM as a sender in Brevo, or enable ALLOW_DEV_OTP for on-screen codes.'
          );
        }
        if (/OTP_PEPPER|Email not configured/i.test(raw)) {
          throw new Error('Server email auth is misconfigured (OTP_PEPPER / BREVO_API_KEY). Check Render env vars.');
        }
        throw new Error(friendlyAuthError(raw));
      }
      setStep('code');
      setMsg(data.devCode ? `Dev code: ${data.devCode}` : 'Code sent — check inbox and spam.');
    } catch (e) {
      setErr(e.message || 'Failed to send code');
    } finally {
      setBusy(false);
    }
  };

  const verifyCode = async () => {
    setBusy(true); setErr('');
    try {
      const r = await fetch(API_BASE + '/api/auth/email/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim(), code: code.trim() }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || !data.ok) throw new Error(friendlyAuthError(data.error || 'Invalid code'));
      const sess = { token: data.token, email: data.email, expiresAt: data.expiresAt };
      setSession(sess);
      onAuthed(sess);
    } catch (e) {
      setErr(e.message || 'Login failed');
    } finally {
      setBusy(false);
    }
  };

  // Theme tokens (ui-ux-pro-max) — follow data-theme on .omni-root
  const bg = 'var(--void)';
  const panel = 'var(--panel)';
  const panel2 = 'var(--panel2)';
  const border = 'var(--border)';
  const text = 'var(--text)';
  const dim = 'var(--textDim)';
  const faint = 'var(--textFaint)';
  const green = 'var(--emerald)';
  const red = 'var(--coral)';

  const submit = (e) => {
    e.preventDefault();
    if (busy) return;
    if (step === 'email') { if (email.includes('@')) requestCode(); }
    else if (code.length === 6) verifyCode();
  };

  return (
    <div className="lg">
      <aside className="lg-story" aria-hidden="false">
        <div className="lg-brand">
          <span className="lg-mark">Ω</span>
          <span className="lg-word">Omnicee</span>
        </div>
        <div className="lg-pitch">
          <h1>Know why the engine is waiting, not only when it fires.</h1>
          <p>Omnicee scores every market, shows how close each one is to qualifying, and explains every refusal in plain language before you risk a cent.</p>
        </div>
        <div className="lg-sample" role="img" aria-label="Example: Gold is waiting with a score of 55 against the 75 needed">
          <div className="lg-sample-tag">Example of a verdict</div>
          <div className="lg-srow">
            <span className="lg-ssym">Gold</span>
            <span className="lg-schip"><i />Waiting</span>
            <span className="lg-strack"><b /><u /></span>
            <span className="lg-swhy">Needs 20 more points to qualify. Smart-money agent disagrees with the setup.</span>
          </div>
        </div>
      </aside>

      <main className="lg-formwrap">
        {onToggleTheme && (
          <button type="button" className="lg-theme" onClick={onToggleTheme} aria-label={theme === 'light' ? 'Switch to dark mode' : 'Switch to light mode'}>
            {theme === 'light' ? <Moon size={17} /> : <Sun size={17} />}
          </button>
        )}
        <form className="lg-card" onSubmit={submit} noValidate>
          <div className="lg-mobilebrand"><span className="lg-mark">Ω</span><span className="lg-word">Omnicee</span></div>
          <h2>{step === 'email' ? 'Sign in' : 'Check your email'}</h2>
          <p className="lg-lede">
            {step === 'email'
              ? 'Enter your email and we will send a 6-digit code. Your session stays on this device.'
              : `We sent a 6-digit code to ${email.trim()}. It expires in 10 minutes.`}
          </p>

          <label className="lg-field">
            Email address
            <input
              className="lg-input" type="email" value={email} onChange={e => setEmail(e.target.value)}
              placeholder="you@company.com" autoComplete="email" enterKeyHint="next" aria-required="true"
              autoFocus={step === 'email'} readOnly={step === 'code'}
            />
          </label>

          {step === 'code' && (
            <label className="lg-field">
              Verification code
              <input
                className="lg-input lg-code" type="text" inputMode="numeric" maxLength={6} value={code}
                onChange={e => setCode(e.target.value.replace(/\D/g, ''))} placeholder="000000"
                autoComplete="one-time-code" enterKeyHint="done" aria-label="Six digit verification code" autoFocus
              />
            </label>
          )}

          {msg ? <p role="status" className="lg-note ok">{msg}</p> : null}
          {err ? <p role="alert" className="lg-note bad">{err}</p> : null}

          <div className="lg-actions">
            {step === 'email' ? (
              <button type="submit" className="lg-btn primary" disabled={busy || !email.includes('@')} aria-busy={busy ? 'true' : 'false'}>
                {busy ? 'Sending code' : 'Email me a code'}
              </button>
            ) : (
              <>
                <button type="button" className="lg-btn" disabled={busy} onClick={() => { setStep('email'); setCode(''); setErr(''); setMsg(''); }}>Change email</button>
                <button type="submit" className="lg-btn primary" disabled={busy || code.length !== 6}>
                  {busy ? 'Checking' : 'Sign in'}
                </button>
              </>
            )}
          </div>
          {step === 'code' && (
            <p style={{ marginTop: 16 }}>
              <button type="button" className="lg-text" disabled={busy} onClick={requestCode}>Send a new code</button>
            </p>
          )}

          <div className="lg-foot">
            On a phone, use Add to Home Screen. On a computer, use the install icon in the address bar.<br />
            Developed by James Yelbert
          </div>
        </form>
      </main>
    </div>
  );
}

/* ── Live-feed hook — probes the real API once; on success it polls the
   documented REST routes, on failure it falls back to the original
   self-contained simulator so the dashboard is never just a blank
   loading screen. ──────────────────────────────────────────────────── */
function useLiveFeed(authKey) {
  const [mode, setMode] = useState('live'); // always show shell; never blank on checking
  const [now, setNow] = useState(Date.now());
  const [prices, setPrices] = useState(() => {
    const c = loadDeskCache();
    const base = Object.fromEntries(SYMBOLS.map(s => [s, null]));
    if (c?.prices) for (const s of SYMBOLS) if (c.prices[s] != null) base[s] = c.prices[s];
    return base;
  });
  const [quotes, setQuotes] = useState(() => {
    const c = loadDeskCache();
    const base = Object.fromEntries(SYMBOLS.map(s => [s, null]));
    if (c?.quotes) for (const s of SYMBOLS) if (c.quotes[s]) base[s] = c.quotes[s];
    return base;
  });
  const [calendar, setCalendar] = useState([]);
  const [levels, setLevels] = useState({});
  const [changes, setChanges] = useState(() => Object.fromEntries(SYMBOLS.map(s => [s, null])));
  const [flash, setFlash] = useState({});
  const [signals, setSignals] = useState(() => {
    const c = loadDeskCache();
    return Array.isArray(c?.signals) ? c.signals.slice(0, 40) : [];
  });
  const [signalToast, setSignalToast] = useState(null);
  const [auditLog, setAuditLog] = useState([]);
  const [engineHealth, setEngineHealth] = useState(null);
  const [equityCurve, setEquityCurve] = useState([]);
  const [stats, setStats] = useState(null);
  const [outlook, setOutlook] = useState(null);
  const [deskBrief, setDeskBrief] = useState(null);
  const [heatmapTiles, setHeatmapTiles] = useState(null);
  const [feedHealth, setFeedHealth] = useState(null);
  const [uptimeSec, setUptimeSec] = useState(null);
  const [eaAuthIssue, setEaAuthIssue] = useState(null);
  // Null until a real EA-reported balance (POST /api/ea/balance) arrives via
  // poll or the 'balance' socket channel — DashTab/RiskTab show "—" until then.
  const [accountBalance, setAccountBalance] = useState(null);
  const [equityCurveLive, setEquityCurveLive] = useState(false);
  // FIX (Known gap #1): "Prices tick from signals, not a true feed." True,
  // whenever the socket below actually connects — this just tracks that so
  // the UI can show whether it's on tick-by-tick push or 5s-poll fallback.
  const [socketLive, setSocketLive] = useState(false);
  const [analysisLive, setAnalysisLive] = useState(null); // { symbol, timeframe, ts }
  const [cryptoVolAlerts, setCryptoVolAlerts] = useState([]);
  const [news, setNews] = useState(null);
  const [sentiment, setSentiment] = useState(null);
  const [journalStats, setJournalStats] = useState(null);
  const [learningProfiles, setLearningProfiles] = useState(null);
  const [relativeStrength, setRelativeStrength] = useState(null);
  const [opportunities, setOpportunities] = useState([]);
  const [hurstBoard, setHurstBoard] = useState(null); // separate Hurst analysis layer
  const priceRef = useRef(prices);
  priceRef.current = prices;
  // FIX: source-priority resolution (mt5_ea > tradingview > deriv > ...)
  // used to be duplicated here (priceSourceRef/SRC_RANK, removed) — moved
  // to api/server.js's market_update handler instead, which has better
  // information to make this call (visibility into every source's actual
  // write, not just whatever happened to reach one client) and resolves
  // it once for every consumer rather than each client recomputing it.
  // /api/market and the socket 'market' push are both already the
  // winning value by the time they get here.

  /* Reachability probe against the unauthenticated /health route. Render's
     free tier can take 30-60s+ to wake a cold instance, so a single
     2.5s-timeout attempt was permanently latching mode='demo' for the rest
     of the session even when the backend was fine — just asleep. Now: show
     demo immediately (never a blank/stuck "Connecting" screen) but keep
     retrying every 4s in the background, and flip to live the instant the
     backend answers — no manual refresh required. */
  const [wakingBackend, setWakingBackend] = useState(false);
  const [wakeAttempts, setWakeAttempts] = useState(0);
  useEffect(() => {
    let cancelled = false;
    let timer = null;
    let attempts = 0;
    // Always paint the desk shell. Never block on auth headers or JSON parse.
    setMode('live');
    const tryProbe = () => {
      if (cancelled) return;
      attempts += 1;
      setWakeAttempts(attempts);
      // Cap visible "waking" banner so the UI never looks stuck loading forever.
      // Keep retrying quietly in the background after that.
      if (attempts <= 24) setWakingBackend(true);
      else setWakingBackend(false);

      probeBackend(attempts < 6 ? 5000 : 8000)
        .then(() => {
          if (cancelled) return;
          setMode('live');
          setWakingBackend(false);
        })
        .catch(() => {
          if (cancelled) return;
          setMode('live');
          timer = setTimeout(tryProbe, attempts < 10 ? 2000 : 5000);
        });
    };
    tryProbe();
    return () => { cancelled = true; if (timer) clearTimeout(timer); };
  }, []);

  /* Persist last desk snapshot so reopen is never blank */
  useEffect(() => {
    saveDeskCache({ prices, quotes, signals: (signals || []).slice(0, 40) });
  }, [prices, quotes, signals]);

  /* Clock runs regardless of mode. */

  useEffect(() => {
    const clock = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(clock);
  }, []);

  useEffect(() => {
    if (!signalToast) return undefined;
    const tmr = setTimeout(() => setSignalToast(null), 8000);
    return () => clearTimeout(tmr);
  }, [signalToast]);

  /* Web-push alerts. PWA service-worker registration lives in main.jsx's
     registerServiceWorker(); this asks for notification permission and, once
     granted, registers this browser for signal alerts (see lib/push.js). */
  useEffect(() => {
    if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
      // Ask early so phone/desktop alerts work when first signal fires
      setTimeout(() => {
        try { Notification.requestPermission().then((r) => { if (r === 'granted') enablePushAlerts(authHeaders); }); } catch (_) {}
      }, 1200);
    } else if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
      enablePushAlerts(authHeaders);
    }
  }, []);

  /* Live polling — real backend. Fast loop covers signals/stats (the
     things worth refreshing every few seconds); slow loop covers
     outlook/heatmap/audit-trail/feed-health (heavier, computed routes
     that 503 until the trading engine finishes booting, so failures here
     are expected right after a cold start and just retry next tick). */
  const [fetchErrors, setFetchErrors] = useState({});
  const recordFetch = (key, promise) => promise
    .then(r => { setFetchErrors(prev => (prev[key] ? { ...prev, [key]: null } : prev)); return r; })
    .catch(err => {
      const msg = String(err?.message || err || '');
      // Silent for cold-start / rate-limit / abort — friends should not see a wall of API errors
      const silent = /409|429|Abort|timeout|AUTH_REQUIRED|Failed to fetch|NetworkError|503|502/i.test(msg);
      if (!silent) setFetchErrors(prev => ({ ...prev, [key]: msg }));
      else setFetchErrors(prev => (prev[key] ? { ...prev, [key]: null } : prev));
      throw err;
    });

  useEffect(() => {
    // No session yet (login screen): do not poll or open a socket. Every call would be a
    // guaranteed 401, and late 401s used to wipe the session created a moment later.
    if (mode !== 'live' || !authKey) return;
    let cancelled = false;

    const pullFast = async () => {
      try {
        const r = await recordFetch('market', omniFetch(`/api/market?symbols=${SYMBOLS.join(',')}`));
        if (!cancelled && r.ok && Array.isArray(r.market)) {
          setPrices(prev => {
            const next = { ...prev };
            r.market.forEach(m => {
              if (!m.symbol || m.price == null || !(m.symbol in next)) return;
              const bid = m.bid != null ? Number(m.bid) : null;
              const ask = m.ask != null ? Number(m.ask) : null;
              const mid = (Number.isFinite(bid) && Number.isFinite(ask)) ? (bid + ask) / 2 : Number(m.price);
              next[m.symbol] = mid;
            });
            return next;
          });
          setQuotes(prev => {
            const next = { ...prev };
            r.market.forEach(m => {
              if (!m.symbol || m.price == null) return;
              const src = m.source || 'unknown';
              {
                const bid = m.bid != null ? Number(m.bid) : prev[m.symbol]?.bid ?? null;
                const ask = m.ask != null ? Number(m.ask) : prev[m.symbol]?.ask ?? null;
                const mid = (Number.isFinite(bid) && Number.isFinite(ask)) ? (bid + ask) / 2 : Number(m.price);
                next[m.symbol] = {
                  price: mid,
                  bid: Number.isFinite(bid) ? bid : null,
                  ask: Number.isFinite(ask) ? ask : null,
                  source: src,
                  ts: Date.now(),
                };
              }
            });
            return next;
          });
          setChanges(prev => {
            const next = { ...prev };
            r.market.forEach(m => { if (m.symbol && m.change != null && m.symbol in next) next[m.symbol] = Number(m.change); });
            return next;
          });
        }
      } catch (_) { /* market snapshots are optional; socket ticks may be live */ }
      try {
        const r = await recordFetch('signals', omniFetch(`/api/signals?limit=40`));
        if (!cancelled && r.ok) {
          const normalized = r.signals.map(normalizeSignal);
          setSignals(normalized);
          setPrices(prev => {
            const next = { ...prev };
            normalized.forEach(s => { if (s.symbol && s.currentPrice) next[s.symbol] = s.currentPrice; });
            return next;
          });
        }
      } catch (_) { /* keep last-known signals on a transient failure */ }
      try {
        const r = await recordFetch('stats', omniFetch('/api/stats'));
        if (!cancelled && r.ok) {
          setStats(r.stats);
          // FIX (Known gap #3): real balance, once an MT5 EA has reported
          // one via POST /api/ea/balance. Stays null (→ demo fallback in
          // DashTab/RiskTab) until then, e.g. before any EA is connected.
          if (r.accountBalance != null) setAccountBalance(Number(r.accountBalance));
        }
      } catch (_) { /* stats optional */ }
    };
    const pullSlow = async () => {
      try { const r = await recordFetch('audit-trail', omniFetch('/api/audit-trail?limit=50')); if (!cancelled && r.ok) setAuditLog([...(r.nearMisses||[]), ...(r.entries||[])].slice(0, 50)); } catch (_) {}
      try { const r = await recordFetch('health', omniFetch('/api/health')); if (!cancelled && (r.ok || r.status === 'ok')) { setFeedHealth(r.feeds); setEngineHealth(r.engine || null); } } catch (_) {}
      try { const r = await recordFetch('outlook', omniFetch('/api/outlook')); if (!cancelled && r.ok) setOutlook(r.outlook); } catch (_) {}
      try { const r = await recordFetch('desk-brief', omniFetch('/api/desk-brief')); if (!cancelled && r.ok) setDeskBrief(r); } catch (_) {}
      try {
        let events = [];
        try {
          const r = await recordFetch('calendar', omniFetch('/api/calendar'));
          if (r && Array.isArray(r.events) && r.events.length) events = r.events;
        } catch (_) {}
        // If API empty (Render often 429 on Forex Factory), load from the browser IP
        if (!events.length) {
          try {
            events = await fetchCalendarFromBrowser();
          } catch (_) {}
        }
        if (!cancelled) setCalendar(events);
      } catch (_) {}
      try { const r = await recordFetch('levels', omniFetch('/api/levels')); if (!cancelled && r.ok && r.levels) setLevels(r.levels); } catch (_) {}
      try { const r = await recordFetch('heatmap', omniFetch('/api/heatmap')); if (!cancelled && r.ok) setHeatmapTiles(r.tiles); } catch (_) {}
      try {
        const r = await omniFetch('/health');
        if (!cancelled && r.ok) {
          setUptimeSec(r.uptime);
          // FIX: EA auth failures were only visible in Render's server
          // logs, rate-limited to once/minute so they wouldn't get lost
          // in spam — but nobody looks at server logs while trading, and
          // the actual visible symptom (chart quietly staying on Deriv
          // forever) looks identical to a chart bug, not an auth problem.
          // Surface it in the UI instead. Only flag it "active" if a
          // failure happened recently (last 3 min) — EA_SECRET being
          // fixed should clear this within a poll cycle or two, not
          // require a redeploy to stop showing a stale warning.
          const recent = r.eaAuthLastFailureAt && (Date.now() - r.eaAuthLastFailureAt) < 180000;
          setEaAuthIssue(recent ? { failures: r.eaAuthFailures, lastAt: r.eaAuthLastFailureAt } : null);
        }
      } catch (_) {}
      // FIX (Known gap #2): "Equity curve stays illustrative even in live
      // mode ... worth adding a db.getEquityCurve() + route." Realized-trade
      // curve, ~20s refresh (same cadence as the other heavier routes here)
      // — a brand-new deployment with zero closed trades yet returns an
      // empty curve, so keep the demo-seeded one on screen until real
      // points exist rather than blanking the chart.
      try {
        const r = await recordFetch('equity-curve', omniFetch('/api/equity-curve?limit=300'));
        if (!cancelled && r.ok && Array.isArray(r.curve) && r.curve.length > 1) {
          setEquityCurve(r.curve.map((pt, i) => ({ t: i, equity: pt.balance, timestamp: pt.timestamp, symbol: pt.symbol, result: pt.result })));
          setEquityCurveLive(true);
        }
      } catch (_) {}
      try { const r = await recordFetch('news', omniFetch('/api/news')); if (!cancelled && r.ok) setNews(Array.isArray(r.news) ? r.news : []); } catch (_) {}
      try { const r = await recordFetch('sentiment', omniFetch('/api/sentiment')); if (!cancelled && r.ok) setSentiment(r); } catch (_) {}
      try { const r = await recordFetch('journal', omniFetch('/api/journal')); if (!cancelled && r.ok) setJournalStats(r.stats); } catch (_) {}
      try { const r = await recordFetch('learning', omniFetch('/api/learning?limit=20')); if (!cancelled && r.ok) setLearningProfiles(r.profiles); } catch (_) {}
      try { const r = await recordFetch('hurst', omniFetch('/api/hurst')); if (!cancelled && r.ok) setHurstBoard(Array.isArray(r.board) ? r.board : []); } catch (_) {}
      try {
        const r = await recordFetch('watchlist', omniFetch('/api/watchlist'));
        if (!cancelled && r.ok) {
          setRelativeStrength(r.relativeStrength);
          setOpportunities(Array.isArray(r.opportunities) ? r.opportunities : []);
        }
      } catch (_) {}
    };

    pullFast(); pullSlow();
    const fastTimer = setInterval(pullFast, 2500);
    const slowTimer = setInterval(pullSlow, 20000);
    return () => { cancelled = true; clearInterval(fastTimer); clearInterval(slowTimer); };
  }, [mode, authKey]);

  /* FIX (Known gap #1): "Prices tick from signals, not a true feed ...
     connectOmniceeSocket()'s market handler is the fix if you switch to
     sockets." index.js emits market_update (→ io.emit('market', ...), see
     api/server.js's forward('market_update', 'market', ...)) on every raw
     price tick, throttled to ~1/sec/symbol — a real feed, unlike the REST
     poll above which only moves a price when a fresh signal references it.
     Dynamically imported rather than a static top-level `import { io } from
     'socket.io-client'` — this file is also used as a standalone preview
     outside the real Vite build (see the comment on API_BASE above, and
     webapp-react/README.md), where that package isn't resolvable. A failed
     dynamic import is caught and simply leaves the REST-polling price
     updates above as the only source, so this only adds capability and
     never breaks the existing fallback chain (probe → live/demo, and now
     within live: socket → poll). */
  useEffect(() => {
    // No session yet (login screen): do not poll or open a socket. Every call would be a
    // guaranteed 401, and late 401s used to wipe the session created a moment later.
    if (mode !== 'live' || !authKey) return;
    let socket = null;
    let cancelled = false;

    import('socket.io-client').then(({ io }) => {
      if (cancelled) return;
      const session = getSession();
      socket = io(API_BASE || undefined, {
        path: '/socket.io',
        auth: {
          sessionToken: session?.token || undefined,
        },
        // Prefer websocket; polling is fallback (Render / proxies)
        transports: ['websocket', 'polling'],
        upgrade: true,
        // --- Reconnection (desk must survive cold starts + mobile sleep) ---
        reconnection: true,
        reconnectionAttempts: Infinity,
        reconnectionDelay: 800,           // first retry
        reconnectionDelayMax: 12000,      // cap backoff
        randomizationFactor: 0.35,        // jitter to avoid thundering herd
        timeout: 15000,                   // connect timeout
        autoConnect: true,
        forceNew: false,
        withCredentials: false,
      });

      const markLive = () => { if (!cancelled) setSocketLive(true); };
      const markDown = () => { if (!cancelled) setSocketLive(false); };

      socket.on('connect', () => {
        markLive();
        if (!cancelled) setWakingBackend(false);
        // Re-subscribe / request snapshot after every (re)connect
        try {
          socket.emit('subscribe', { channels: ['market', 'signal', 'balance'] });
          socket.emit('get_history', { limit: 40 });
        } catch (_) {}
      });
      socket.on('disconnect', (reason) => {
        markDown();
        // Server-initiated or transport close → client will auto-reconnect
        // 'io client disconnect' means we called disconnect() on purpose
        if (reason === 'io server disconnect') {
          try { socket.connect(); } catch (_) {}
        }
      });
      socket.on('connect_error', () => markDown());
      socket.on('reconnect_attempt', () => markDown());
      socket.on('reconnect', () => {
        markLive();
        try {
          // Refresh auth payload in case session rotated while offline
          const s = getSession();
          if (s?.token) socket.auth = { ...(socket.auth || {}), sessionToken: s.token };
          socket.emit('subscribe', { channels: ['market', 'signal', 'balance'] });
          socket.emit('get_history', { limit: 40 });
        } catch (_) {}
      });
      socket.on('reconnect_error', () => markDown());
      socket.on('reconnect_failed', () => markDown());
      socket.on('engine_ready', () => { if (!cancelled) setWakingBackend(false); });
      socket.on('connected', () => markLive());

      // Browser went offline/online — force reconnect path
      const onOffline = () => markDown();
      const onOnline = () => {
        try {
          if (socket && !socket.connected) socket.connect();
        } catch (_) {}
      };
      // Mobile: tab backgrounded for a long time → socket often dead on resume
      const onVisible = () => {
        if (document.visibilityState !== 'visible') return;
        try {
          if (socket && !socket.connected) socket.connect();
          else if (socket?.connected) {
            socket.emit('subscribe', { channels: ['market', 'signal', 'balance'] });
          }
        } catch (_) {}
      };
      window.addEventListener('offline', onOffline);
      window.addEventListener('online', onOnline);
      document.addEventListener('visibilitychange', onVisible);
      socket._omniNetHandlers = { onOffline, onOnline, onVisible };

      // Application-level heartbeat — keeps Render/proxies from dropping idle sockets
      let hbTimer = null;
      const sendHeartbeat = () => {
        try {
          if (socket?.connected) socket.emit('heartbeat', { t: Date.now() });
        } catch (_) {}
      };
      hbTimer = setInterval(sendHeartbeat, 12000);
      socket.on('heartbeat_ack', () => { if (!cancelled) setSocketLive(true); });
      socket._omniHbTimer = hbTimer;

      socket.on('market', payload => {
        if (cancelled || !payload?.symbol || payload.price == null || !(payload.symbol in BASE_PRICE)) return;
        const sym = payload.symbol;
        const src = payload.source || 'unknown';
        const prevPrice = priceRef.current[sym];
        setFlash(f => ({ ...f, [sym]: payload.price >= prevPrice ? 'up' : 'down' }));
        setPrices(prev => ({ ...prev, [sym]: Number(payload.price) }));
        setQuotes(prev => ({
          ...prev,
          [sym]: {
            price: Number(payload.price),
            bid: payload.bid != null ? Number(payload.bid) : prev[sym]?.bid ?? null,
            ask: payload.ask != null ? Number(payload.ask) : prev[sym]?.ask ?? null,
            source: src,
            ts: Date.now(),
          },
        }));
        if (payload.change != null) {
          setChanges(c => ({ ...c, [sym]: payload.change }));
        } else {
          // Fallback only if the backend ever omits it — real % change vs a
          // frozen 2024 demo constant is nonsense, so anchor to the last
          // known live price instead of BASE_PRICE.
          setChanges(c => ({ ...c, [sym]: prevPrice ? ((payload.price - prevPrice) / prevPrice) * 100 : (c[sym] ?? 0) }));
        }
      });

      // FIX: the actual point of "connect the agents/pipeline to the
      // frontend live data" — new signals previously only reached the UI
      // via the 5s /api/signals poll above. index.js's agents already emit
      // a 'signal' event on the shared bus the instant one fires; this
      // just subscribes to it, so a signal appears on screen within
      // milliseconds of the pipeline generating it, not up to 5s later.
      // dedupe by id since the next poll will also pick this signal up
      // once Mongo (or the server's memory cache) has it.
      socket.on('signal', payload => {
        if (cancelled || !payload) return;
        const norm = normalizeSignal(payload);
        if (!norm.id) norm.id = `live-${norm.symbol}-${norm.timeframe}-${norm.timestamp || Date.now()}`;
        const action = String(norm.action || '').toUpperCase();
        const isFire = action === 'BUY' || action === 'SELL';
        const sc = signalScore(norm);

        // Instant tray update (ws) — poll remains as backup
        setSignals(prev => {
          if (prev.some(s => s.id === norm.id)) return prev;
          let next = prev;
          if (!isFire) {
            next = prev.filter(s => !(
              String(s.action).toUpperCase() === 'WAIT'
              && s.symbol === norm.symbol
              && s.timeframe === norm.timeframe
            ));
          }
          return [norm, ...next].slice(0, 200);
        });

        // FIRE only for toast/chime/notify — match pipeline floor (50)
        if (!isFire) return;
        if (sc < 50) return;
        // Prefer real approvals; still allow high-score FIRE without gate object
        if (norm.gate?.status && ['wait', 'near_miss', 'blocked', 'gated'].includes(String(norm.gate.status).toLowerCase())) return;

        try {
          if (loadSoundPref()) playSignalChime(normalizeDirection(action));
        } catch (_) {}
        setSignalToast({ id: norm.id, symbol: norm.symbol, action, score: norm.score, timeframe: norm.timeframe, at: Date.now() });
        try {
          if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
            const title = `OMNICEE ${norm.symbol} ${action}`;
            const body = `Score ${sc} · ${norm.timeframe || ''} · entry ${norm.entry ?? '—'}`;
            try {
              new Notification(title, { body, icon: '/icons/icon-192.png', tag: `fire-${norm.symbol}-${action}`, renotify: true });
            } catch (_) {}
            navigator.serviceWorker?.getRegistration?.().then(reg => {
              if (reg?.showNotification) {
                reg.showNotification(title, { body, icon: '/icons/icon-192.png', tag: `fire-${norm.symbol}-${action}`, data: { url: '/' } });
              }
            }).catch(() => {});
          }
        } catch (_) { /* optional */ }
      });

      // Complements the /api/stats poll above with push updates the
      // instant a new EA balance report lands, instead of waiting up to 5s.
      socket.on('balance', payload => {
        if (!cancelled && payload?.balance != null) setAccountBalance(Number(payload.balance));
      });

      // After reconnect: full price map from server cache
      socket.on('market_snapshot', payload => {
        if (cancelled || !payload?.prices) return;
        const nextPrices = {};
        const nextQuotes = {};
        for (const [sym, snap] of Object.entries(payload.prices)) {
          const price = Number(snap?.price ?? snap?.mid);
          if (!Number.isFinite(price)) continue;
          nextPrices[sym] = price;
          nextQuotes[sym] = {
            price,
            bid: snap.bid != null ? Number(snap.bid) : null,
            ask: snap.ask != null ? Number(snap.ask) : null,
            source: snap.source || 'snapshot',
            ts: payload.at || Date.now(),
          };
        }
        if (Object.keys(nextPrices).length) {
          setPrices(prev => ({ ...prev, ...nextPrices }));
          setQuotes(prev => ({ ...prev, ...nextQuotes }));
        }
      });

      socket.on('history', payload => {
        if (cancelled || !Array.isArray(payload?.signals)) return;
        const incoming = payload.signals.map(normalizeSignal).filter(s => s?.id);
        if (!incoming.length) return;
        setSignals(prev => {
          const seen = new Set(prev.map(s => s.id));
          const merged = [...prev];
          for (const s of incoming) {
            if (seen.has(s.id)) continue;
            seen.add(s.id);
            merged.push(s);
          }
          return merged
            .sort((a, b) => (b.timestamp || 0) - (a.timestamp || 0))
            .slice(0, 200);
        });
      });

      socket.on('subscribed', () => { /* ack — connection is fully live */ });

      // Real-time analysis pulse (from scheduleLiveAnalysis / runAnalysisCycle)
      socket.on('telemetry', payload => {
        if (cancelled || !payload) return;
        if (payload.type === 'analysis_live' || payload.type === 'signal_approved') {
          setAnalysisLive({
            symbol: payload.symbol,
            timeframe: payload.timeframe,
            type: payload.type,
            ts: payload.timestamp || Date.now(),
          });
        }
        if (payload.type === 'crypto_volatility_alert' || payload.type === 'crypto_volatility' || payload.type === 'gold_volatility') {
          setCryptoVolAlerts(prev => [payload, ...prev].slice(0, 20));
        }
      });
      socket.on('crypto_volatility_alert', payload => {
        if (cancelled || !payload) return;
        setCryptoVolAlerts(prev => [payload, ...prev].slice(0, 20));
        // Only notify on high/severe — low severity was spamming the phone
        const sev = String(payload.severity || '').toLowerCase();
        if (sev !== 'high' && sev !== 'severe') return;
        try {
          if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
            new Notification(`OMNICEE VOL ${payload.symbol}`, {
              body: payload.message || `${payload.absPct}% in ${payload.window}`,
              tag: `vol-${payload.symbol}`,
            });
          }
        } catch (_) {}
      });
      socket.on('hurst', payload => {
        if (cancelled || !payload) return;
        if (Array.isArray(payload.board)) setHurstBoard(payload.board);
      });
      socket.on('regime', payload => {
        if (cancelled || !payload?.symbol) return;
        // light touch: fold into outlook-like local note via analysisLive
        setAnalysisLive(prev => ({
          ...(prev || {}),
          symbol: payload.symbol,
          timeframe: payload.timeframe,
          regime: payload.regime || payload.state,
          ts: Date.now(),
          type: 'regime',
        }));
      });
      socket.on('feed_health', payload => {
        if (!cancelled && payload) setFeedHealth(payload.feeds || payload);
      });
      socket.on('risk', payload => {
        if (!cancelled && payload) {
          /* risk push available for Desk/System; keep stats fresh */
        }
      });
    }).catch(() => {
      /* socket.io-client not resolvable in this environment — REST polling
         above already covers prices/stats, so the dashboard runs slightly
         less real-time, not broken. */
    });

    return () => {
      cancelled = true;
      try {
        if (socket?._omniNetHandlers) {
          const { onOffline, onOnline, onVisible } = socket._omniNetHandlers;
          window.removeEventListener('offline', onOffline);
          window.removeEventListener('online', onOnline);
          document.removeEventListener('visibilitychange', onVisible);
        }
      } catch (_) {}
      try { socket?.removeAllListeners?.(); } catch (_) {}
      try { if (socket?._omniHbTimer) clearInterval(socket._omniHbTimer); } catch (_) {}
      try { socket?.disconnect(); } catch (_) {}
      setSocketLive(false);
    };
  }, [mode, authKey]);

  return {
    now, prices, quotes, changes, flash, signals, calendar, levels, auditLog, engineHealth, equityCurve, equityCurveLive,
    stats, outlook, heatmapTiles, feedHealth, uptimeSec, accountBalance, socketLive, analysisLive, cryptoVolAlerts,
    news, sentiment, journalStats, learningProfiles, relativeStrength, opportunities, hurstBoard, deskBrief, fetchErrors,
    mode, connected: mode === 'live', wakingBackend, wakeAttempts, eaAuthIssue,
    signalToast, dismissSignalToast: () => setSignalToast(null),
  };
}

/* ── Navigation model ───────────────────────────────────────────────── */
const TABS = [
  { key: 'DASH', label: 'Home', fkey: 'F1', icon: LayoutDashboard },
  { key: 'CHARTS', label: 'Charts', fkey: 'F2', icon: TrendingUp },
  { key: 'OPPS', label: 'Opps', fkey: 'F3', icon: Flame },
  { key: 'SIGNALS', label: 'Signals', fkey: 'F4', icon: Radio },
  { key: 'NEWS', label: 'News', fkey: 'F5', icon: Newspaper },
  { key: 'ANALYSIS', label: 'Radar', fkey: 'F6', icon: Layers },
  { key: 'MONITOR', label: 'System', fkey: 'F7', icon: Activity },
  { key: 'SCAN', label: 'Scanner', fkey: 'F8', icon: Radar },
];

function TopBar({ now, mode, socketLive, analysisLive, wakingBackend, onCommand, soundOn, onToggleSound, userEmail, onLogout, theme, onToggleTheme }) {
  const [cmd, setCmd] = useState('');
  const time = new Date(now).toISOString().slice(11, 19);
  const date = new Date(now).toISOString().slice(0, 10);
  const status = {
    checking: wakingBackend
      ? { label: 'Connecting · Waking Backend', color: 'var(--gold)', pulse: true }
      : { label: 'Connecting', color: 'var(--gold)', pulse: true },
    live: { label: 'Live', color: 'var(--emerald)', pulse: true },
  }[mode] || { label: 'Offline', color: 'var(--coral)', pulse: false };
  return (
    <div className="omni-topbar flex items-center gap-2 sm:gap-4 px-2 sm:px-4 py-2.5 border-b shrink-0">
      <div className="flex items-center gap-2 shrink-0">
        <div className="w-8 h-8 rounded-lg flex items-center justify-center font-display text-[17px]"
          style={{ background: 'var(--panel2)', color: 'var(--brass)', border: '1px solid var(--border)' }}>Ω</div>
        <span className="font-display text-[21px] hidden xs:inline sm:inline" style={{ color: 'var(--text)', letterSpacing: '-0.01em', fontWeight: 600 }}>Omnicee</span>
      </div>
      <div className="flex-1 flex items-center gap-2 min-w-0 max-w-full sm:max-w-md omni-hide-xs">
        <Terminal size={14} style={{ color: 'var(--textFaint)' }} />
        <input
          value={cmd}
          onChange={e => setCmd(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && cmd.trim()) { onCommand(cmd.trim()); setCmd(''); } }}
          placeholder="Jump to a tab or market"
          aria-label="Jump to a tab or market"
          className="omni-cmd text-[13px] w-full bg-transparent outline-none"
          style={{ color: 'var(--text)', borderBottom: '1px solid var(--border)' }}
        />
      </div>
      <div className="flex items-center gap-2 sm:gap-3 ml-auto shrink-0">
        <button
          type="button"
          onClick={onToggleTheme}
          className="omni-chip flex items-center justify-center rounded p-1.5 min-w-[40px] min-h-[40px]"
          title={theme === 'light' ? 'Switch to dark mode' : 'Switch to light mode'}
          aria-label={theme === 'light' ? 'Dark mode' : 'Light mode'}
          style={{ color: 'var(--text)', background: 'var(--panel2)' }}
        >
          {theme === 'light' ? <Moon size={16} /> : <Sun size={16} />}
        </button>
        <button
          type="button"
          onClick={() => { onToggleSound?.(); if (!soundOn) { getAudioCtx()?.resume?.(); playSignalChime('neutral'); } }}
          className="omni-chip flex items-center justify-center rounded p-1.5 min-w-[36px] min-h-[36px]"
          title={soundOn ? 'Mute signal sounds' : 'Unmute signal sounds'}
          aria-label={soundOn ? 'Mute' : 'Unmute'}
          style={{ color: soundOn ? 'var(--emerald)' : 'var(--textFaint)', background: 'var(--panel2)' }}
        >
          {soundOn ? <Volume2 size={16} /> : <VolumeX size={16} />}
        </button>
        <span className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: status.color }}>
          <Circle size={7} fill="currentColor" className={status.pulse ? 'omni-pulse' : ''} />
          {status.label}
        </span>
        {mode === 'live' && (
          <>
            <span
              className="text-[11.5px] px-2 py-0.5 rounded-full hidden sm:inline"
              style={{ color: socketLive ? 'var(--emerald)' : 'var(--textDim)', border: `1px solid ${socketLive ? 'var(--emerald)' : 'var(--border)'}` }}
              title={socketLive ? 'Tick-by-tick prices over Socket.IO' : 'Falling back to 5s REST polling'}
            >
              {socketLive ? 'Live push' : 'Polling'}
            </span>
            <span className="text-[11.5px] px-2 py-0.5 rounded-full hidden xs:inline"
              style={{ color: analysisLive ? 'var(--brass)' : 'var(--textDim)', border: `1px solid ${analysisLive ? 'var(--brass)' : 'var(--border)'}` }}
              title={analysisLive ? `${analysisLive.symbol || ''} ${analysisLive.timeframe || ''}` : '—'}>
              {analysisLive ? `Scanning ${analysisLive.symbol || ''}`.trim() : 'Idle'}
            </span>
          </>
        )}
        <span className="font-mono text-[11px] hidden md:inline" style={{ color: 'var(--textDim)' }}>{date}</span>
        <span className="font-mono text-[11px] sm:text-[12px] font-semibold" style={{ color: 'var(--text)' }}>{time}</span>
        {userEmail && (
          <span className="font-mono text-[10px] hidden lg:inline max-w-[140px] truncate" style={{ color: 'var(--textFaint)' }} title={userEmail}>
            {userEmail}
          </span>
        )}
        {onLogout && (
          <button
            type="button"
            onClick={onLogout}
            className="text-[13px] font-semibold px-3 py-1.5 rounded-lg"
            style={{ color: 'var(--textDim)', border: '1px solid var(--border)', background: 'var(--panel2)' }}
            title="Sign out or switch account"
          >
            Sign out
          </button>
        )}
      </div>
    </div>
  );
}

function TickerTape({ prices, changes, flash, quotes }) {
  // Smooth continuous strip — duplicate symbols for seamless marquee
  const syms = [...SYMBOLS, ...SYMBOLS];
  return (
    <div className="omni-ticker-wrap border-b overflow-hidden shrink-0" style={{ borderColor: 'var(--border)', background: 'var(--panel)' }}>
      <div className="omni-ticker-track flex items-center gap-6 px-3 py-1.5 font-mono text-[11px] whitespace-nowrap">
        {syms.map((sym, i) => {
          const q = quotes?.[sym];
          const mid = q?.price ?? prices?.[sym];
          const bid = q?.bid;
          const ask = q?.ask;
          const ch = changes?.[sym];
          const up = ch == null ? null : ch >= 0;
          const fl = flash[sym];
          return (
            <span key={`${sym}-${i}`} className="inline-flex items-center gap-2 shrink-0"
              style={{
                color: 'var(--text)',
                background: fl === 'up' ? 'rgba(31,227,168,0.12)' : fl === 'down' ? 'rgba(255,84,112,0.12)' : 'transparent',
                borderRadius: 4,
                padding: '1px 6px',
                transition: 'background 0.15s',
              }}>
              <span style={{ color: 'var(--textFaint)' }}>{typeof symLabel === 'function' ? symLabel(sym) : sym}</span>
              {bid != null && ask != null ? (
                <>
                  <span style={{ color: 'var(--coral)' }}>{fmtPrice(sym, bid)}</span>
                  <span style={{ color: 'var(--textFaint)' }}>/</span>
                  <span style={{ color: 'var(--emerald)' }}>{fmtPrice(sym, ask)}</span>
                </>
              ) : mid != null ? (
                <span style={{ color: 'var(--text)' }}>{fmtPrice(sym, mid)}</span>
              ) : (
                <span style={{ color: 'var(--textFaint)' }}>—</span>
              )}
              {ch != null && (
                <span style={{ color: up ? 'var(--emerald)' : 'var(--coral)' }}>{fmtPct(ch)}</span>
              )}
              {(q?.source === 'mt5_ea' || q?.source === 'deriv' || q?.source === 'tradingview') && (
                <span style={{ color: 'var(--gold)', fontSize: 9 }}>
                  {sourceLabel(q?.source)}
                </span>
              )}
            </span>
          );
        })}
      </div>
    </div>
  );
}

function NavBar({ active, onSelect }) {
  return (
    <nav className="omni-nav" role="navigation" aria-label="Main">
      {TABS.map(t => (
        <button
          key={t.key}
          type="button"
          onClick={() => onSelect(t.key)}
          aria-label={t.label}
          aria-current={active === t.key ? 'page' : undefined}
          className="omni-nav-btn flex flex-col items-center justify-center gap-1 transition-colors"
          style={{
            color: active === t.key ? 'var(--emerald)' : 'var(--textDim)',
            background: active === t.key ? 'var(--panel2)' : 'transparent',
            borderTop: active === t.key ? '2px solid var(--emerald)' : '2px solid transparent',
          }}
        >
          <t.icon size={18} strokeWidth={active === t.key ? 2.25 : 1.75} aria-hidden="true" />
          <span className="font-mono text-[9px] uppercase tracking-wide leading-none">{t.label}</span>
        </button>
      ))}
    </nav>
  );
}

function sessionNameUtc(hour) {
  if (hour >= 0 && hour < 8) return { name: 'Asia', note: '' };
  if (hour >= 8 && hour < 13) return { name: 'London', note: '' };
  if (hour >= 13 && hour < 16) return { name: 'Overlap', note: '' };
  if (hour >= 16 && hour < 21) return { name: 'New York', note: '' };
  return { name: 'Off-peak', note: '' };
}

function MarketVoice({ now, signals, quotes, outlook, mode }) {
  const hour = new Date(now).getUTCHours();
  const sess = sessionNameUtc(hour);
  const recent = signals.slice(0, 8);
  const bull = recent.filter(s => s.action === 'BUY' || s.action === 'LONG').length;
  const bear = recent.filter(s => s.action === 'SELL' || s.action === 'SHORT').length;
  const liveCount = Object.values(quotes || {}).filter(q => q?.source === 'mt5_ea').length;
  const lines = [];
  lines.push(`${sess.name} session (UTC ${String(hour).padStart(2, '0')}:00). ${sess.note}`);
  if (liveCount > 0) lines.push(`Broker feed live on ${liveCount}/${SYMBOLS.length} symbols — prices are Exness/MT5 based.`);
  else lines.push('Waiting for prices…');
  if (recent.length === 0) lines.push('No signals fired yet this window. System is scanning; it only speaks when confluence clears the gate.');
  else lines.push(`Recent book: ${bull} bullish / ${bear} bearish of last ${recent.length} signals.`);
  if (outlook?.narrative) lines.push(String(outlook.narrative).slice(0, 220));
  const dayBias = bull > bear + 1 ? 'Day lean: buyers have been more active in recent signals.'
    : bear > bull + 1 ? 'Day lean: sellers have been more active in recent signals.'
    : 'Day lean: mixed — no strong one-sided pressure from recent signals.';
  lines.push(dayBias);

  return (
    <div className="omni-panel p-3 md:p-4">
      <SectionHeader icon={Globe2} title="Market voice" sub="session · day bias" />
      <ul className="space-y-2 mt-1">
        {lines.map((line, i) => (
          <li key={i} className="font-mono text-[11px] md:text-[12px] leading-relaxed flex gap-2" style={{ color: i === 0 ? 'var(--text)' : 'var(--textDim)' }}>
            <span style={{ color: 'var(--emerald)' }}>▸</span>
            <span>{line}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/* ── WHAT TO EXPECT (session / today / this week) ──────────────────────
 * Session context, regime, and COT-extreme data were already computed by
 * MarketOutlookBuilder and existed — buried as a single 220-char
 * truncated line inside MarketVoice's ticker. This surfaces the same
 * data as three clearly labeled sections instead of prose someone has
 * to read past the ellipsis to get anything from. "This Week" pulls
 * from the calendar prop (the actual /api/calendar data — outlook
 * deliberately doesn't carry calendar; see market-outlook.js's note
 * field) since that's the correct source, not a new one.
 */
function WhatToExpect({ outlook, calendar, now, mode }) {
  const live = mode === 'live' && outlook;
  if (!live) return null;

  // FIX: adopted MarketOutlookBuilder.sessionInfo()'s canonical shape
  // ({name, note, utcHour, label}) after a concurrent session built the
  // same session-context idea independently, with better session
  // boundaries (splits London/NY overlap from plain NY) and a genuinely
  // useful human-readable .note instead of a bare liquidity adjective.
  const session = outlook.session || { name: 'Off-hours', utcHour: new Date(now).getUTCHours(), note: '', label: 'Off-hours' };

  const symbols = outlook.symbols || [];
  const withRegime = symbols.filter(s => s.regime && s.regime !== 'UNKNOWN');
  const ranked = [...withRegime].sort((a, b) => (Number(b.tradeability) || 0) - (Number(a.tradeability) || 0));
  const best = ranked[0];
  const gated = symbols.filter(s => s.sessionStatus && s.sessionStatus !== 'CLEAR');
  const extremes = symbols.filter(s => s.institutionalPositioning?.isExtreme);

  const weekEvents = (calendar || [])
    .filter(e => Number.isFinite(e.time) && e.time > now && e.time < now + 7 * 86400000)
    .filter(e => String(e.impact || '').toLowerCase() !== 'low')
    .sort((a, b) => a.time - b.time)
    .slice(0, 5);

  const fmtCountdown = (ms) => {
    const h = ms / 3600000;
    if (h < 1) return `${Math.round(ms / 60000)}m`;
    if (h < 24) return `${h.toFixed(1)}h`;
    return `${Math.round(h / 24)}d`;
  };

  return (
    <div className="omni-panel p-3">
      <SectionHeader icon={Globe2} title="What to Expect" sub="session · today · this week" />
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mt-1">
        <div>
          <div className="font-mono text-[9px] uppercase tracking-wider mb-1.5" style={{ color: 'var(--textFaint)' }}>This Session</div>
          <div className="text-[13px] font-medium mb-1" style={{ color: 'var(--text)' }}>{session.name}</div>
          <div className="font-mono text-[10px]" style={{ color: 'var(--textDim)' }}>
            {String(session.utcHour).padStart(2, '0')}:00 UTC{session.note ? ` — ${session.note}` : ''}
          </div>
        </div>

        <div>
          <div className="font-mono text-[9px] uppercase tracking-wider mb-1.5" style={{ color: 'var(--textFaint)' }}>Today</div>
          {best ? (
            <>
              <div className="text-[13px] font-medium mb-1" style={{ color: 'var(--text)' }}>
                Focus: {best.symbol} <span style={{ color: 'var(--textDim)', fontWeight: 400 }}>({best.regime})</span>
              </div>
              <div className="font-mono text-[10px]" style={{ color: 'var(--textDim)' }}>
                {gated.length > 0 ? `${gated.length} symbol${gated.length > 1 ? 's' : ''} session-gated` : 'No session gates active'}
                {extremes.length > 0 && ` · ${extremes.length} COT extreme`}
              </div>
            </>
          ) : (
            <div className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>No regime scores yet — waiting on OHLC candles.</div>
          )}
        </div>

        <div>
          <div className="font-mono text-[9px] uppercase tracking-wider mb-1.5" style={{ color: 'var(--textFaint)' }}>This Week</div>
          {weekEvents.length > 0 ? (
            <div className="space-y-1">
              {weekEvents.map((e, i) => (
                <div key={i} className="font-mono text-[10px] flex items-center gap-1.5" style={{ color: 'var(--textDim)' }}>
                  <span style={{ color: String(e.impact).toLowerCase() === 'high' ? 'var(--coral)' : 'var(--gold)' }}>●</span>
                  <span className="truncate" style={{ color: 'var(--text)' }}>{e.name}</span>
                  <span style={{ color: 'var(--textFaint)', flexShrink: 0 }}>in {fmtCountdown(e.time - now)}</span>
                </div>
              ))}
            </div>
          ) : (
            <div className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>No high/medium-impact events in the next 7 days.</div>
          )}
        </div>
      </div>
    </div>
  );
}


/** Vibe-style multi-agent desk brief — Session / Regime / Signals / Macro / Risk */
function DeskBriefPanel({ brief, mode }) {
  const live = mode === 'live' && brief?.ok && Array.isArray(brief.teams);
  if (!live) {
    return (
      <div className="omni-panel p-3">
        <SectionHeader icon={Layers} title="Desk Brief" sub="" />
        <WaitingForBackend height={88} label="Loading…" />
      </div>
    );
  }
  return (
    <div className="omni-panel p-3 space-y-2">
      <SectionHeader
        icon={Layers}
        title="Desk Brief"
        sub={`${brief.session?.label || 'Session'} · ${new Date(brief.generatedAt || Date.now()).toUTCString().slice(17, 25)} UTC`}
      />
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-2">
        {brief.teams.map((team) => (
          <div key={team.id} className="omni-panel2 p-2.5 space-y-1.5">
            <div className="font-mono text-[10px] uppercase tracking-wider" style={{ color: 'var(--gold)' }}>{team.title}</div>
            <div className="text-[12px] leading-snug" style={{ color: 'var(--text)' }}>{team.summary}</div>
            {(team.bullets || []).slice(0, 4).map((b, i) => (
              <div key={i} className="font-mono text-[10px] leading-snug" style={{ color: 'var(--textDim)' }}>· {b}</div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

/* ── DASH ───────────────────────────────────────────────────────────── */


/** TradingView advanced chart (real-time when TV data available) */
const TV_SYMBOL = {
  XAUUSD: 'OANDA:XAUUSD',
  EURUSD: 'OANDA:EURUSD',
  GBPUSD: 'OANDA:GBPUSD',
  USDJPY: 'OANDA:USDJPY',
  BTCUSDT: 'BINANCE:BTCUSDT',
  ETHUSDT: 'BINANCE:ETHUSDT',
  USOIL: 'TVC:USOIL',
  UUP: 'AMEX:UUP',
};

function TradingViewChart({ symbol, className = '', theme = 'dark' }) {
  const hostRef = useRef(null);
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return undefined;
    let cancelled = false;
    const id = `tv_${symbol}_${Math.random().toString(36).slice(2, 8)}`;
    const tvTheme = theme === 'light' ? 'light' : 'dark';

    const boot = () => {
      if (cancelled || !window.TradingView || !hostRef.current) return;
      hostRef.current.innerHTML = '';
      const box = document.createElement('div');
      box.id = id;
      box.style.width = '100%';
      box.style.height = '100%';
      hostRef.current.appendChild(box);
      try {
        // eslint-disable-next-line no-new
        new window.TradingView.widget({
          autosize: true,
          symbol: TV_SYMBOL[symbol] || symbol,
          interval: '15',
          timezone: 'Etc/UTC',
          theme: tvTheme,
          style: '1',
          locale: 'en',
          toolbar_bg: tvTheme === 'light' ? '#eef2f7' : '#0b1220',
          enable_publishing: false,
          hide_top_toolbar: false,
          hide_legend: false,
          hide_side_toolbar: typeof window !== 'undefined' && window.innerWidth < 768,
          allow_symbol_change: false,
          withdateranges: true,
          details: false,
          hotlist: false,
          calendar: false,
          studies: ['STD;EMA'],
          container_id: id,
        });
      } catch (e) {
        console.warn('[TV]', e.message);
      }
    };

    const loadScript = () => new Promise((resolve) => {
      if (window.TradingView) { resolve(); return; }
      const existing = document.querySelector('script[data-omni-tv]');
      if (existing) {
        if (window.TradingView) resolve();
        else existing.addEventListener('load', () => resolve(), { once: true });
        return;
      }
      const s = document.createElement('script');
      s.src = 'https://s3.tradingview.com/tv.js';
      s.async = true;
      s.dataset.omniTv = '1';
      s.onload = () => resolve();
      s.onerror = () => resolve();
      document.head.appendChild(s);
    });

    loadScript().then(boot);
    return () => {
      cancelled = true;
      try { if (hostRef.current) hostRef.current.innerHTML = ''; } catch (_) {}
    };
  }, [symbol, theme]);

  return <div ref={hostRef} className={`omni-tv-host ${className}`.trim()} />;
}

/** Charts tab — mobile-first TradingView desk (phone layout is the source of truth) */
function ChartsTab({ quotes, mode, signals, theme, chartSymbol, onSymbolChange }) {
  const [localSymbol, setLocalSymbol] = useState(chartSymbol || 'XAUUSD');
  const [chartExpanded, setChartExpanded] = useState(false);
  const [railOpen, setRailOpen] = useState(true);
  const isMobile = useIsMobile();
  const stripRef = useRef(null);
  const signalStripRef = useRef(null);

  const active = chartSymbol || localSymbol;
  const setActive = useCallback((sym) => {
    setLocalSymbol(sym);
    onSymbolChange?.(sym);
  }, [onSymbolChange]);

  const goPrev = useCallback(() => setActive(cycleIndex(SYMBOLS, active, -1)), [active, setActive]);
  const goNext = useCallback(() => setActive(cycleIndex(SYMBOLS, active, 1)), [active, setActive]);

  useEffect(() => {
    if (chartSymbol) setLocalSymbol(chartSymbol);
  }, [chartSymbol]);
  useEffect(() => {
    const onKey = (e) => {
      if (e.key === 'Escape' && chartExpanded) setChartExpanded(false);
      if (e.key === 'ArrowLeft') goPrev();
      if (e.key === 'ArrowRight') goNext();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [chartExpanded, goPrev, goNext]);
  useEffect(() => {
    document.body.classList.toggle('omni-chart-expanded-lock', chartExpanded);
    document.body.classList.toggle('omni-chart-expanded', chartExpanded);
    return () => {
      document.body.classList.remove('omni-chart-expanded-lock');
      document.body.classList.remove('omni-chart-expanded');
    };
  }, [chartExpanded]);

  // Swipe on toolbar / edge pads: left = next symbol, right = prev
  const symbolSwipe = useSwipe({
    onLeft: goNext,
    onRight: goPrev,
    threshold: 40,
    enabled: true,
  });

  const q = quotes?.[active];
  const liveSignals = useMemo(
    () => (signals || [])
      .filter((s) => s.symbol === active && isFireAction(s.action))
      .sort((a, b) => (b.timestamp || 0) - (a.timestamp || 0))
      .slice(0, 12),
    [signals, active],
  );
  const latest = liveSignals[0];
  const toggleExpand = () => setChartExpanded((v) => !v);

  // Keep active symbol card in view on the horizontal strip
  useEffect(() => {
    const root = stripRef.current;
    if (!root) return;
    const el = root.querySelector('.omni-sym-card.is-on');
    if (el?.scrollIntoView) {
      el.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' });
    }
  }, [active]);

  return (
    <div className={`omni-charts-grid${chartExpanded ? ' is-chart-expanded' : ''}${railOpen ? '' : ' is-rail-collapsed'}${isMobile ? ' is-mobile' : ''}`}>
      {/* Row 1: prev / active quote / next / Full — swipeable */}
      <div
        className="omni-panel omni-charts-toolbar"
        {...symbolSwipe}
        style={{ touchAction: 'pan-y' }}
      >
        <button type="button" className="omni-sym-nav" onClick={goPrev} aria-label="Previous symbol">
          <ChevronLeft size={20} />
        </button>
        <div className="omni-charts-active">
          <div className="omni-charts-active-sym">{symLabel(active)}</div>
          <div className="omni-charts-active-px">
            {q?.bid != null && q?.ask != null ? (
              <>
                <span className="omni-px-bid">{fmtPrice(active, q.bid)}</span>
                <span className="omni-px-sep">/</span>
                <span className="omni-px-ask">{fmtPrice(active, q.ask)}</span>
              </>
            ) : q?.price != null ? (
              <span className="omni-px-mid">{fmtPrice(active, q.price)}</span>
            ) : (
              <span className="omni-px-wait">—</span>
            )}
          </div>
          <div className="omni-charts-active-src" />
        </div>
        <button type="button" className="omni-sym-nav" onClick={goNext} aria-label="Next symbol">
          <ChevronRight size={20} />
        </button>
        <button
          type="button"
          className={`omni-chart-expand-btn${chartExpanded ? ' is-exit' : ''}`}
          onClick={toggleExpand}
          aria-pressed={chartExpanded}
          aria-label={chartExpanded ? 'Exit full chart' : 'Expand chart full screen'}
        >
          {chartExpanded ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
          <span className="omni-hide-xs">{chartExpanded ? 'Exit' : 'Full'}</span>
        </button>
      </div>

      {/* Row 2: symbol cards */}
      <div
        ref={stripRef}
        className="omni-charts-quote-strip"
        role="tablist"
        aria-label="Symbols"
      >
        {SYMBOLS.map((sym) => {
          const qq = quotes?.[sym];
          const bid = qq?.bid ?? qq?.price;
          const on = active === sym;
          return (
            <button
              key={`cq-${sym}`}
              type="button"
              role="tab"
              aria-selected={on}
              onClick={() => setActive(sym)}
              className={`omni-sym-card${on ? ' is-on' : ''}`}
            >
              <span className="omni-sym-card-name">{symLabel(sym)}</span>
              
              {bid != null ? (
                <span className="omni-sym-card-px tabular-nums">
                  {qq?.bid != null && qq?.ask != null ? (
                    <>
                      <span className="omni-px-bid">{fmtPrice(sym, qq.bid)}</span>
                      <span className="omni-px-sep">/</span>
                      <span className="omni-px-ask">{fmtPrice(sym, qq.ask)}</span>
                    </>
                  ) : (
                    <span className="omni-px-mid">{fmtPrice(sym, bid)}</span>
                  )}
                </span>
              ) : (
                <span className="omni-sym-card-px omni-px-wait">…</span>
              )}
            </button>
          );
        })}
      </div>

      {/* Row 3: chart + edge gesture pads (do not block TV center) */}
      <div className="omni-panel omni-charts-stage">
        <ErrorBoundary key={`tv-${active}-${theme || 'dark'}${chartExpanded ? '-full' : ''}`} label="TradingView">
          <TradingViewChart symbol={active} theme={theme} />
        </ErrorBoundary>
        <div
          className="omni-gesture-edge omni-gesture-edge--left"
          {...symbolSwipe}
          aria-hidden
        />
        <div
          className="omni-gesture-edge omni-gesture-edge--right"
          {...symbolSwipe}
          aria-hidden
        />
        <button
          type="button"
          className={`omni-chart-fab${chartExpanded ? ' is-exit' : ''}`}
          onClick={toggleExpand}
          aria-pressed={chartExpanded}
          aria-label={chartExpanded ? 'Exit full chart' : 'Expand chart full screen'}
        >
          {chartExpanded ? <Minimize2 size={18} /> : <Maximize2 size={18} />}
          <span className="omni-hide-xs">{chartExpanded ? 'Exit' : 'Full'}</span>
        </button>
        {latest && !chartExpanded && (
          <div className="omni-chart-hud" role="status" aria-live="polite">
            <div className="omni-chart-hud-row">
              <span
                className="omni-chart-hud-act"
                style={{ color: latest.action === 'BUY' || latest.action === 'LONG' ? 'var(--emerald)' : 'var(--coral)' }}
              >
                {latest.action}
              </span>
              <span>{symLabel(latest.symbol)}</span>
              <span style={{ color: 'var(--textDim)' }}>{latest.timeframe}</span>
              <span className="omni-chart-hud-score">{gradeFor(signalScore(latest))} {signalScore(latest)}</span>
            </div>
            <div className="omni-chart-hud-levels">
              E {fmtPrice(latest.symbol, latest.entry)} · SL {fmtPrice(latest.symbol, latest.stopLoss)} · TP {fmtPrice(latest.symbol, latest.targets?.[0])}
            </div>
            <div className="omni-chart-hud-meta">
              {timeAgo(latest.timestamp)}
            </div>
          </div>
        )}
      </div>

      {/* Row 4: touch-friendly signal strip */}
      <div className="omni-panel omni-charts-rail">
        <button
          type="button"
          className="omni-charts-rail-head"
          onClick={() => setRailOpen((v) => !v)}
          aria-expanded={railOpen}
        >
          <span>Signals · {symLabel(active)}</span>
          <span className="omni-charts-rail-count">{liveSignals.length}</span>
          <span className="omni-charts-rail-hint">{''}</span>
          <ChevronDown size={14} style={{ transform: railOpen ? 'rotate(180deg)' : 'none', marginLeft: 'auto' }} aria-hidden />
        </button>
        {railOpen && (
          <div
            ref={signalStripRef}
            className="omni-charts-rail-body omni-scroll omni-signal-strip"
            aria-label="Signal strip"
          >
            {liveSignals.length === 0 ? (
              <div className="omni-charts-rail-empty">
                No active signals
              </div>
            ) : (
              liveSignals.map((s, idx) => (
                <article
                  key={s.id || `${s.symbol}-${s.timestamp}-${idx}`}
                  className="omni-sig-card"
                >
                  <div className="omni-sig-card-top">
                    <span
                      className="omni-sig-pill"
                      style={{
                        color: s.action === 'BUY' || s.action === 'LONG' ? 'var(--emerald)' : 'var(--coral)',
                        background: s.action === 'BUY' || s.action === 'LONG'
                          ? 'rgba(34,197,94,0.14)'
                          : 'rgba(248,113,113,0.14)',
                      }}
                    >
                      {s.action}
                    </span>
                    <span style={{ color: 'var(--textDim)' }}>{s.timeframe}</span>
                    <span className="omni-sig-score">{signalScore(s)}</span>
                  </div>
                  <div className="omni-sig-card-levels">
                    <span>E {fmtPrice(s.symbol, s.entry)}</span>
                    <span>SL {fmtPrice(s.symbol, s.stopLoss)}</span>
                    <span>TP {fmtPrice(s.symbol, s.targets?.[0])}</span>
                  </div>
                  <div className="omni-sig-card-meta">
                    {timeAgo(s.timestamp)} · {s.gate?.status || 'pending'}
                  </div>
                </article>
              ))
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function DashTab({ prices, quotes, changes, mode, analysisLive, socketLive, cryptoVolAlerts, onOpenChart }) {
  return (
    <div className="p-2 sm:p-3 space-y-3 w-full">
      <div className="omni-panel px-3 py-2 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[11px]" style={{ color: 'var(--textDim)' }}>
        <span style={{ color: socketLive ? 'var(--emerald)' : 'var(--textFaint)' }}>{socketLive ? '● LIVE' : '○ OFF'}</span>
        <span style={{ color: analysisLive ? 'var(--gold)' : 'var(--textFaint)' }}>
          {analysisLive ? `${analysisLive.symbol || ''} ${analysisLive.timeframe || ''}` : '—'}
        </span>
      </div>
      {Array.isArray(cryptoVolAlerts) && cryptoVolAlerts.length > 0 && (
        <div className="omni-panel px-3 py-2 space-y-1">
          {cryptoVolAlerts.slice(0, 4).map((al, i) => (
            <div key={i} className="font-mono text-[11px] flex flex-wrap gap-2" style={{ color: al.direction === 'UP' ? 'var(--emerald)' : 'var(--coral)' }}>
              <span>{al.symbol}</span>
              <span>{al.direction}</span>
              <span>{al.absPct}%</span>
            </div>
          ))}
        </div>
      )}
      <div className="omni-home-grid">
        {SYMBOLS.map(sym => {
          const qq = quotes?.[sym];
          const ch = changes?.[sym];
          const up = ch == null ? null : ch >= 0;
          const bid = qq?.bid ?? qq?.price ?? prices?.[sym];
          const ask = qq?.ask ?? qq?.price ?? prices?.[sym];
          return (
            <button
              type="button"
              key={sym}
              className="omni-panel omni-quote-card p-3 font-mono"
              onClick={() => onOpenChart?.(sym)}
              aria-label={`Open ${symLabel(sym)} chart`}
            >
              <div className="flex items-center justify-between gap-2 mb-2">
                <span className="text-[13px] font-semibold truncate" style={{ color: 'var(--text)' }}>{symLabel(sym)}</span>
                {ch != null && (
                  <span className="text-[11px] tabular-nums" style={{ color: up ? 'var(--emerald)' : 'var(--coral)' }}>{fmtPct(ch)}</span>
                )}
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div className="rounded px-2 py-1.5 min-w-0" style={{ background: 'color-mix(in srgb, var(--coral) 12%, transparent)' }}>
                  <div className="text-[9px] uppercase tracking-wider" style={{ color: 'var(--textFaint)' }}>Bid</div>
                  <div className="text-[13px] tabular-nums font-semibold truncate" style={{ color: 'var(--coral)' }}>{fmtPrice(sym, bid)}</div>
                </div>
                <div className="rounded px-2 py-1.5 min-w-0" style={{ background: 'color-mix(in srgb, var(--emerald) 12%, transparent)' }}>
                  <div className="text-[9px] uppercase tracking-wider" style={{ color: 'var(--textFaint)' }}>Ask</div>
                  <div className="text-[13px] tabular-nums font-semibold truncate" style={{ color: 'var(--emerald)' }}>{fmtPrice(sym, ask)}</div>
                </div>
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
}

/* ── OPPORTUNITIES SCREENER ─────────────────────────────────────────
   Backend already ranked these (signal-pipeline/opportunity-ranker.js,
   broadcast + /api/watchlist) — this tab was the missing piece: the
   frontend fetched /api/watchlist for relativeStrength only and threw
   the ranked `opportunities` array away. This just displays it. */
function OpportunitiesTab({ opportunities, mode, onOpenChart }) {
  const live = mode === 'live';
  const list = useMemo(() => {
    const arr = Array.isArray(opportunities) ? opportunities.slice() : [];
    return arr.sort((a, b) => (b.score || 0) - (a.score || 0));
  }, [opportunities]);

  if (!live) {
    return (
      <div className="p-3 w-full">
        <div className="omni-panel p-4">
          <SectionHeader icon={Flame} title="Opportunities" />
          <WaitingForBackend height={180} label="Connecting…" />
        </div>
      </div>
    );
  }

  return (
    <div className="p-3 w-full space-y-3">
      <SectionHeader icon={Flame} title="Opportunities" sub={`${list.length}`} />
      {list.length === 0 ? (
        <div className="omni-panel p-4 font-mono text-[12px]" style={{ color: 'var(--textFaint)' }}>No ranked setups</div>
      ) : (
        <div className="omni-opps-list space-y-3">
          {list.map((o, i) => {
            const fire = o.fired || isFireAction(o.action);
            const act = String(o.action || 'WAIT').toUpperCase();
            const color = act === 'BUY' || act === 'LONG' ? 'var(--emerald)' : act === 'SELL' || act === 'SHORT' ? 'var(--coral)' : 'var(--textDim)';
            return (
              <button
                type="button"
                key={o.id || `${o.symbol}-${o.timeframe}-${i}`}
                className="omni-panel omni-opp-card w-full text-left p-4 font-mono"
                onClick={() => onOpenChart?.(o.symbol)}
                style={{ borderColor: fire ? 'color-mix(in srgb, var(--emerald) 40%, var(--border))' : undefined }}
              >
                <div className="flex items-center gap-3 flex-wrap">
                  <span className="text-[12px] font-bold" style={{ color }}>{act}</span>
                  <span className="text-[13px] font-semibold" style={{ color: 'var(--text)' }}>{symLabel(o.symbol)}</span>
                  <span className="text-[11px]" style={{ color: 'var(--textDim)' }}>{o.timeframe || ''}</span>
                  <span className="ml-auto text-[13px] font-bold" style={{ color: 'var(--gold)' }}>{o.score != null ? Number(o.score).toFixed(0) : '—'}</span>
                </div>
                {(o.entry != null || o.stopLoss != null) && (
                  <div className="mt-2 text-[11px] flex flex-wrap gap-x-3 gap-y-1" style={{ color: 'var(--textDim)' }}>
                    {o.entry != null && <span>E {fmtPrice(o.symbol, o.entry)}</span>}
                    {o.stopLoss != null && <span>SL {fmtPrice(o.symbol, o.stopLoss)}</span>}
                    {o.targets?.[0] != null && <span>TP {fmtPrice(o.symbol, o.targets[0])}</span>}
                  </div>
                )}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function SignalsTab({ signals, prices, quotes, analysisLive, socketLive, mode, onOpenChart }) {
  const [expanded, setExpanded] = useState(null);
  const [desk, setDesk] = useState('ALL');
  const [onlyFire, setOnlyFire] = useState(true);
  const DESKS = {
    ALL: SYMBOLS,
    GOLD: ['XAUUSD'],
    OIL: ['USOIL'],
    DXY: ['UUP'],
    CRYPTO: ['BTCUSDT', 'ETHUSDT'],
    FX: ['EURUSD', 'GBPUSD', 'USDJPY'],
  };
  const deskSymbols = DESKS[desk] || SYMBOLS;
  const filtered = useMemo(() => {
    const allow = DESKS[desk] || SYMBOLS;
    const list = (signals || []).filter(s => {
      if (!allow.includes(s.symbol)) return false;
      if (onlyFire && !isFireAction(s.action)) return false;
      return true;
    });
    return list.slice().sort((a, b) => {
      const fa = isFireAction(a.action) ? 0 : 1;
      const fb = isFireAction(b.action) ? 0 : 1;
      return fa - fb || signalScore(b) - signalScore(a) || (b.timestamp || 0) - (a.timestamp || 0);
    });
  }, [signals, desk, onlyFire]);
  const fireCount = (signals || []).filter(s => isFireAction(s.action)).length;

  return (
    <div className="p-2 sm:p-3 space-y-2 sm:space-y-3 w-full max-w-[100vw]">
      <div className="omni-sr-only" aria-live="polite">{fireCount} live fire signals</div>
      <div className="flex items-center gap-2 flex-wrap">
        <SectionHeader
          icon={Radio}
          title="Live signals"
          sub={`${filtered.length} · ${socketLive ? 'push' : 'poll'} · ${analysisLive ? `scan ${analysisLive.symbol || ''} ${analysisLive.timeframe || ''}`.trim() : 'idle'}`}
        />
        <div className="ml-auto flex gap-1 flex-wrap">
          <button type="button" onClick={() => setOnlyFire(v => !v)}
            className="omni-chip font-mono text-[10px] px-2.5 py-1 rounded uppercase min-h-[40px]"
            aria-pressed={onlyFire}
            style={{ background: onlyFire ? 'var(--emerald)' : 'var(--panel2)', color: onlyFire ? 'var(--inkOnAccent)' : 'var(--textDim)' }}>
            {onlyFire ? 'FIRE only' : 'Include WAIT'}
          </button>
          {Object.keys(DESKS).map(d => (
            <button key={d} type="button" onClick={() => setDesk(d)}
              className="omni-chip font-mono text-[10px] px-2.5 py-1 rounded uppercase min-h-[40px]"
              aria-pressed={desk === d}
              style={{ background: desk === d ? 'var(--emerald)' : 'var(--panel2)', color: desk === d ? 'var(--inkOnAccent)' : 'var(--textDim)' }}>
              {d}
            </button>
          ))}
        </div>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-2">
        {deskSymbols.map(sym => {
          const q = quotes?.[sym];
          const mid = q?.price ?? prices?.[sym];
          const n = (signals || []).filter(s => s.symbol === sym && isFireAction(s.action)).length;
          return (
            <button
              key={sym}
              type="button"
              className="omni-panel2 omni-quote-card px-2.5 py-2 font-mono text-[10px]"
              onClick={() => onOpenChart?.(sym)}
              aria-label={`Open ${symLabel(sym)} chart`}
            >
              <div className="flex justify-between mb-1">
                <span style={{ color: 'var(--text)' }}>{symLabel(sym)}</span>
                <span style={{ color: q?.source === 'mt5_ea' || q?.source === 'tradingview' ? 'var(--gold)' : 'var(--textFaint)' }}>
                  {sourceLabel(q?.source)}
                </span>
              </div>
              {q?.bid != null && q?.ask != null ? (
                <div className="flex gap-2">
                  <span style={{ color: 'var(--coral)' }}>{fmtPrice(sym, q.bid)}</span>
                  <span style={{ color: 'var(--emerald)' }}>{fmtPrice(sym, q.ask)}</span>
                </div>
              ) : (
                <div style={{ color: 'var(--textDim)' }}>{fmtPrice(sym, mid)}</div>
              )}
              <div className="mt-1" style={{ color: 'var(--textFaint)' }}>{n} FIRE</div>
            </button>
          );
        })}
      </div>

      {filtered.length === 0 ? (
        <div className="omni-panel p-8 text-[14px] text-center leading-relaxed" style={{ color: 'var(--textDim)' }}>
          No signals right now. The engine only issues one when a market clears every check.
          Open Home to see how close each market is and what is holding it back.
        </div>
      ) : (
        <div className="omni-signals-list">
          {filtered.map(s => {
            const open = expanded === s.id;
            const fire = isFireAction(s.action);
            const actColor = s.action === 'BUY' || s.action === 'LONG' ? 'var(--emerald)' : s.action === 'SELL' || s.action === 'SHORT' ? 'var(--coral)' : 'var(--textFaint)';
            const agents = Array.isArray(s.agents) ? s.agents : [];
            const reasons = Array.isArray(s.reasons) ? s.reasons : [];
            const checklist = s.gate?.checklist && typeof s.gate.checklist === 'object' ? s.gate.checklist : {};
            return (
              <article key={s.id} className="omni-panel overflow-hidden">
                <button
                  type="button"
                  onClick={() => setExpanded(open ? null : s.id)}
                  className="omni-row w-full text-left px-3 py-3 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[12px]"
                  aria-expanded={open}
                >
                  <span className="font-semibold" style={{ color: 'var(--text)' }}>{symLabel(s.symbol)}</span>
                  <span style={{ color: 'var(--textDim)' }}>{s.timeframe || 'H1'}</span>
                  <span style={{ color: actColor, fontWeight: 700 }}>{s.action}</span>
                  <span style={{ color: 'var(--gold)' }}>{gradeFor(signalScore(s))} · {signalScore(s)}</span>
                  {fire && <span style={{ color: 'var(--textDim)' }}>@ {fmtPrice(s.symbol, s.entry)}</span>}
                  <Pill tone={s.gate?.status === 'approved' || s.gate?.status === 'APPROVED' ? 'up' : fire ? 'warn' : 'neutral'}>
                    {s.gate?.status || (fire ? 'FIRE' : 'WAIT')}
                  </Pill>
                  <span className="ml-auto text-[10px] flex items-center gap-1" style={{ color: 'var(--textFaint)' }}>
                    {timeAgo(s.timestamp)}
                    <ChevronDown size={12} style={{ transform: open ? 'rotate(180deg)' : 'none' }} aria-hidden="true" />
                  </span>
                </button>
                {open && (
                  <div className="px-3 pb-3 border-t space-y-3" style={{ borderColor: 'var(--border)', background: 'var(--panel2)' }}>
                    <div className="pt-3 flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px]">
                      <span style={{ color: 'var(--textDim)' }}>Entry <b style={{ color: 'var(--text)' }}>{fmtPrice(s.symbol, s.entry)}</b></span>
                      <span style={{ color: 'var(--textDim)' }}>SL <b style={{ color: 'var(--coral)' }}>{fmtPrice(s.symbol, s.stopLoss)}</b></span>
                      <span style={{ color: 'var(--textDim)' }}>TP1 <b style={{ color: 'var(--emerald)' }}>{fmtPrice(s.symbol, s.targets?.[0])}</b></span>
                      <span style={{ color: 'var(--textDim)' }}>TP2 <b style={{ color: 'var(--emerald)' }}>{fmtPrice(s.symbol, s.targets?.[1])}</b></span>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        className="omni-chip font-mono text-[10px] px-3 py-2 rounded min-h-[40px]"
                        style={{ color: 'var(--inkOnAccent)', background: 'var(--emerald)' }}
                        onClick={() => onOpenChart?.(s.symbol)}
                      >
                        View on chart
                      </button>
                      <button
                        type="button"
                        className="omni-chip font-mono text-[10px] px-3 py-2 rounded min-h-[40px]"
                        style={{ color: 'var(--blue)', border: '1px solid var(--border)', background: 'var(--panel)' }}
                        onClick={() => copySignalExport(s)}
                      >
                        Copy
                      </button>
                    </div>
                    <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
                      <div>
                        <div className="font-mono text-[9px] uppercase mb-2" style={{ color: 'var(--textFaint)' }}>
                          Agents ({s.agreeCount ?? agents.filter(a => a.direction === s.action).length}/{agents.length || 8} aligned)
                        </div>
                        <div className="space-y-1">
                          {agents.length === 0 ? (
                            <div className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>No agent breakdown on this signal.</div>
                          ) : agents.map(a => (
                            <div key={a.agent} className="flex items-center gap-2 font-mono text-[10px]">
                              <span className="w-24 truncate" style={{ color: 'var(--textDim)' }}>{a.agent}</span>
                              <div className="flex-1 h-1 rounded-full overflow-hidden" style={{ background: 'var(--border)' }}>
                                <div className="h-full" style={{ width: `${Math.max(0, Math.min(100, Number(a.score) || 0))}%`, background: a.direction === s.action ? 'var(--emerald)' : 'var(--coral)' }} />
                              </div>
                              <span style={{ color: a.direction === s.action ? 'var(--emerald)' : 'var(--coral)' }}>{a.direction}</span>
                            </div>
                          ))}
                        </div>
                      </div>
                      <div>
                        <div className="font-mono text-[9px] uppercase mb-2" style={{ color: 'var(--textFaint)' }}>Institutional gates</div>
                        <div className="space-y-1.5">
                          {Object.keys(checklist).length === 0 ? (
                            <div className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>Awaiting gate evaluation.</div>
                          ) : Object.entries(checklist).map(([k, ok]) => (
                            <div key={k} className="flex items-center gap-2 font-mono text-[10px]" style={{ color: ok ? 'var(--textDim)' : 'var(--coral)' }}>
                              {ok ? <CheckCircle2 size={12} style={{ color: 'var(--emerald)' }} /> : <XCircle size={12} style={{ color: 'var(--coral)' }} />}
                              {k}
                            </div>
                          ))}
                        </div>
                        <div className="mt-2 font-mono text-[10px]" style={{ color: 'var(--textDim)' }}>
                          Risk: {s.risk?.effectiveRisk ?? '—'}% · max loss ${s.risk?.maxLoss ?? '—'} · {s.risk?.note || '—'}
                        </div>
                      </div>
                      <div>
                        <div className="font-mono text-[9px] uppercase mb-2" style={{ color: 'var(--textFaint)' }}>Validation</div>
                        {s.validation ? (
                          <div className="space-y-1.5 font-mono text-[10px]">
                            <div className="flex items-center justify-between">
                              <span style={{ color: 'var(--textDim)' }}>Monte Carlo</span>
                              <Pill tone={s.validation.monteCarlo?.approved ? 'up' : 'down'}>{s.validation.monteCarlo?.winProbability ?? '—'}% win</Pill>
                            </div>
                            <div className="flex items-center justify-between">
                              <span style={{ color: 'var(--textDim)' }}>Bayesian</span>
                              <Pill tone={s.validation.bayesian?.approved ? 'up' : 'down'}>{s.validation.bayesian?.posterior ?? '—'}</Pill>
                            </div>
                            <div className="flex items-center justify-between">
                              <span style={{ color: 'var(--textDim)' }}>Statistical</span>
                              <Pill tone={s.validation.statistical?.approved ? 'up' : 'down'}>{s.validation.statistical?.passed ?? '—'}/{s.validation.statistical?.total ?? '—'}</Pill>
                            </div>
                            <div className="flex items-center justify-between">
                              <span style={{ color: 'var(--textDim)' }}>Walk-forward</span>
                              <Pill tone={s.validation.walkForward?.robust ? 'up' : 'warn'}>wfe {s.validation.walkForward?.wfe ?? '—'}</Pill>
                            </div>
                          </div>
                        ) : (
                          <div className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>No validation payload on this signal.</div>
                        )}
                      </div>
                      <div>
                        <div className="font-mono text-[9px] uppercase mb-2" style={{ color: 'var(--textFaint)' }}>Why it fired</div>
                        <ul className="space-y-1">
                          {reasons.length === 0 ? (
                            <li className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>No explainer lines.</li>
                          ) : reasons.map((r, i) => (
                            <li key={i} className="font-mono text-[10px] flex gap-1.5" style={{ color: 'var(--textDim)' }}>
                              <ChevronRight size={11} style={{ color: 'var(--violet)', flexShrink: 0, marginTop: 1 }} aria-hidden="true" />{r}
                            </li>
                          ))}
                        </ul>
                      </div>
                    </div>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
      <OutcomesSection signals={signals} request={omniFetch} enabled={mode === 'live'} />
    </div>
  );
}

/* ── NEWS ───────────────────────────────────────────────────────────── */
function NewsTab({ news, mode }) {
  const live = mode === 'live' && Array.isArray(news);
  const [cat, setCat] = useState('all');
  const [selected, setSelected] = useState(null);
  const CATS = [
    { id: 'all', label: 'All markets' },
    { id: 'stocks', label: 'Stocks' },
    { id: 'forex', label: 'Forex' },
    { id: 'crypto', label: 'Crypto' },
    { id: 'macro', label: 'Macro / Fed' },
    { id: 'gold', label: 'Gold' },
    { id: 'oil', label: 'Oil' },
  ];
  const MARKET_RE = /bitcoin|btc|ethereum|eth|crypto|defi|stablecoin|solana|sec\b|etf|binance|coinbase|forex|fx\b|eurusd|gbpusd|usdjpy|currency|dollar|dxy|fed\b|fomc|ecb|boj|boe|cpi|nfp|inflation|interest rate|treasury|yield|gold|xau|oil|wti|brent|opec|nasdaq|s&p|dow jones|stock market|equities|earnings|shares|wall street|nyse|liquidity|central bank|risk.?on|risk.?off|payroll/i;
  const NOISE_RE = /celebrity|sports|football|nba|movie|netflix|recipe|horoscope|weather forecast|gossip/i;
  const CRYPTO_RE = /bitcoin|btc|ethereum|eth|crypto|defi|stablecoin|solana|binance|coinbase|sec\b.*crypto|crypto.*etf/i;
  const FOREX_RE = /forex|fx\b|eurusd|gbpusd|usdjpy|currency|dxy|dollar index|ecb|boj|boe/i;

  const rankItem = (n) => {
    const h = `${n.headline || ''} ${n.summary || ''} ${n.category || ''}`;
    let r = 0;
    if (CRYPTO_RE.test(h)) r += 10;
    if (FOREX_RE.test(h)) r += 10;
    if (/fed\b|fomc|cpi|nfp|inflation/i.test(h)) r += 4;
    if (/gold|xau|oil|wti/i.test(h)) r += 2;
    return r;
  };

  const filtered = !live || !Array.isArray(news) ? null : news
    .filter(n => {
      const h = `${n.headline || ''} ${n.summary || ''} ${n.category || ''}`;
      if (NOISE_RE.test(h)) return false;
      if (!MARKET_RE.test(h)) return false;
      if (cat === 'all') return true;
      const c = (n.category || '').toLowerCase();
      const t = h.toLowerCase();
      if (cat === 'stocks') return /nasdaq|s&p|dow|stock|equit|earning|shares|wall street|nyse|etf/.test(t);
      if (cat === 'crypto') return c === 'crypto' || CRYPTO_RE.test(t);
      if (cat === 'forex') return c === 'forex' || FOREX_RE.test(t) || /eur|gbp|jpy|dollar/.test(t);
      if (cat === 'macro') return /fed\b|fomc|ecb|boj|boe|cpi|nfp|inflation|interest rate|treasury|yield|central bank|payroll/.test(t);
      if (cat === 'gold') return c === 'gold' || /gold|xau|bullion/.test(t);
      if (cat === 'oil') return c === 'oil' || /oil|opec|wti|brent|crude/.test(t);
      return true;
    })
    .slice()
    .sort((a, b) => ((b.datetime || 0) - (a.datetime || 0)) || (rankItem(b) - rankItem(a)));

  const items = filtered;
  const hasBody = (n) => {
    const s = String(n?.summary || '').trim();
    return s.length >= 40;
  };

  const when = (dt) => {
    if (!dt) return '';
    const ms = dt < 1e12 ? dt * 1000 : dt;
    return timeAgo(ms);
  };

  const openExternal = (url) => {
    if (!url) return;
    try {
      window.open(url, '_blank', 'noopener,noreferrer');
    } catch (_) {
      try { window.open(url, '_blank', 'noopener,noreferrer'); } catch (__) {}
    }
  };

  if (selected) {
    const readable = hasBody(selected);
    return (
      <div className="p-2 sm:p-3 space-y-3 w-full max-w-[100vw]">
        <button
          type="button"
          onClick={() => setSelected(null)}
          className="omni-chip font-mono text-[12px] px-3 py-2 rounded min-h-[40px]"
          style={{ color: 'var(--emerald)', border: '1px solid var(--border)', background: 'var(--panel2)' }}
        >
          ← Back to news
        </button>
        <div className="omni-panel p-4 space-y-3">
          {selected.image ? (
            <img
              src={selected.image}
              alt=""
              loading="lazy"
              decoding="async"
              className="w-full rounded object-cover max-h-48"
              style={{ background: 'var(--panel2)' }}
              onError={(e) => { e.currentTarget.style.display = 'none'; }}
            />
          ) : null}
          <div className="font-mono text-[10px] uppercase" style={{ color: 'var(--textFaint)' }}>
            {selected.source || 'Market wire'} · {when(selected.datetime)} ago
            {selected.category ? ` · ${selected.category}` : ''}
          </div>
          <h2 className="text-[18px] font-semibold leading-snug" style={{ color: 'var(--text)' }}>
            {selected.headline}
          </h2>
          <div className="text-[14px] leading-relaxed whitespace-pre-wrap" style={{ color: 'var(--textDim)' }}>
            {readable
              ? selected.summary
              : 'Only a headline is available from this wire — open the source for the full article.'}
          </div>
          {selected.url ? (
            <button
              type="button"
              onClick={() => openExternal(selected.url)}
              className="omni-chip font-mono text-[12px] px-4 py-2.5 rounded min-h-[44px] w-full sm:w-auto"
              style={{
                color: readable ? 'var(--textDim)' : 'var(--inkOnAccent)',
                background: readable ? 'var(--panel)' : 'var(--emerald)',
                border: '1px solid var(--border)',
                fontWeight: readable ? 500 : 700,
              }}
            >
              {readable ? 'Open full article on source' : 'Read full article on source →'}
            </button>
          ) : (
            <div className="font-mono text-[10px]" style={{ color: 'var(--textFaint)' }}>
              No external link provided for this item.
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="p-2 sm:p-3 space-y-2 sm:space-y-3 w-full max-w-[100vw]">
      <SectionHeader icon={Newspaper} title="Market news" sub="Crypto & Forex first · in-app, source link if needed" />
      <div className="flex gap-1 flex-wrap">
        {CATS.map(c => (
          <button key={c.id} type="button" onClick={() => setCat(c.id)}
            className="font-mono text-[10px] px-2.5 py-1.5 rounded uppercase min-h-[32px]"
            style={{ background: cat === c.id ? 'var(--emerald)' : 'var(--panel2)', color: cat === c.id ? 'var(--inkOnAccent)' : 'var(--textDim)' }}>{c.label}</button>
        ))}
      </div>

      {items === null ? (
        <div className="omni-panel p-4"><WaitingForBackend height={200} /></div>
      ) : items.length === 0 ? (
        <div className="omni-panel p-4 font-mono text-[11px]" style={{ color: 'var(--textFaint)' }}>
          No market-relevant headlines yet for this filter.
        </div>
      ) : (
        <div className="omni-panel overflow-hidden">
          <div className="space-y-0 max-h-[min(70vh,640px)] overflow-y-auto omni-scroll">
            {items.map((n, i) => (
              <button
                key={i}
                type="button"
                onClick={() => setSelected(n)}
                className="omni-row w-full flex items-start gap-3 px-3 py-3 text-left border-b"
                style={{ borderColor: 'var(--border)' }}
              >
                {n.image ? (
                  <img src={n.image} alt="" loading="lazy" className="rounded object-cover flex-shrink-0"
                    style={{ width: 64, height: 48, background: 'var(--panel2)' }}
                    onError={(e) => { e.currentTarget.style.display = 'none'; }} />
                ) : (
                  <div className="flex items-center justify-center rounded flex-shrink-0" style={{ width: 64, height: 48, background: 'var(--panel2)' }}>
                    <Newspaper size={16} style={{ color: 'var(--textFaint)' }} />
                  </div>
                )}
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-1.5 mb-0.5 flex-wrap">
                    {CRYPTO_RE.test(`${n.headline} ${n.category}`) && (
                      <span className="font-mono text-[9px] px-1.5 py-0.5 rounded" style={{ color: '#f0b429', background: 'rgba(240,180,41,0.12)' }}>CRYPTO</span>
                    )}
                    {FOREX_RE.test(`${n.headline} ${n.category}`) && (
                      <span className="font-mono text-[9px] px-1.5 py-0.5 rounded" style={{ color: '#5ea8ff', background: 'rgba(94,168,255,0.12)' }}>FOREX</span>
                    )}
                  </div>
                  <div className="text-[13px] leading-snug" style={{ color: 'var(--text)' }}>{n.headline}</div>
                  {n.summary ? (
                    <div className="text-[11px] mt-1 line-clamp-2" style={{ color: 'var(--textDim)' }}>{n.summary}</div>
                  ) : (
                    <div className="text-[10px] mt-1 font-mono" style={{ color: 'var(--textFaint)' }}>Headline only — open source for full story</div>
                  )}
                  <div className="font-mono text-[9px] uppercase mt-1" style={{ color: 'var(--textFaint)' }}>
                    {n.source || 'Wire'} · {when(n.datetime)} ago{n.category ? ` · ${n.category}` : ''}
                  </div>
                </div>
                <ChevronRight size={16} className="shrink-0 mt-1" style={{ color: 'var(--textFaint)' }} />
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/* ── MONITOR ────────────────────────────────────────────────────────── */
function MonitorTab({ auditLog, uptimeSec, mode, fetchErrors, analysisLive, socketLive }) {
  // Deep health (engine / feeds / database / resources). Polled only while this tab is open.
  const [sysStatus, setSysStatus] = useState(null);
  const [sysError, setSysError] = useState(null);
  useEffect(() => {
    if (mode !== 'live') return undefined;
    let cancelled = false;
    const load = async () => {
      try {
        const r = await omniFetch('/api/system-status');
        if (!cancelled) { setSysStatus(r); setSysError(null); }
      } catch (e) {
        if (!cancelled) setSysError(e?.code === 'AUTH_REQUIRED' ? 'sign in to view' : String(e?.message || e));
      }
    };
    load();
    const id = setInterval(load, 15000);
    return () => { cancelled = true; clearInterval(id); };
  }, [mode]);
  const uptimeLabel = mode === 'live' && uptimeSec != null
    ? `${Math.floor(uptimeSec / 3600)}h ${Math.floor((uptimeSec % 3600) / 60)}m`
    : null;
  const activeErrors = Object.entries(fetchErrors || {}).filter(([, v]) => v);

  return (
    <div className="p-3 space-y-3 w-full">
      <div className="omni-panel p-4 space-y-2">
        <SectionHeader icon={Activity} title="System" sub={uptimeLabel || ''} />
        <div className="font-mono text-[12px] flex flex-wrap gap-4" style={{ color: 'var(--textDim)' }}>
          <span style={{ color: socketLive ? 'var(--emerald)' : 'var(--coral)' }}>{socketLive ? '● Socket' : '○ Socket'}</span>
          <span style={{ color: mode === 'live' ? 'var(--emerald)' : 'var(--textFaint)' }}>{mode === 'live' ? 'Backend' : 'Offline'}</span>
          {analysisLive ? <span style={{ color: 'var(--gold)' }}>{analysisLive.symbol} {analysisLive.timeframe}</span> : null}
        </div>
        {activeErrors.length > 0 && (
          <div className="font-mono text-[10px]" style={{ color: 'var(--coral)' }}>
            {activeErrors.slice(0, 3).map(([k, v]) => <div key={k}>{k}: {String(v).slice(0, 80)}</div>)}
          </div>
        )}
      </div>
      {mode === 'live' && (
        <div className="omni-panel p-4">
          <SectionHeader icon={Database} title="Health" sub="engine · feeds · database" />
          <SystemStatusPanel status={sysStatus} error={sysError} />
        </div>
      )}
      {Array.isArray(auditLog) && auditLog.length > 0 && (
        <div className="omni-panel p-4">
          <SectionHeader icon={ScrollText} title="Events" sub={`${Math.min(auditLog.length, 20)}`} />
          <div className="max-h-64 overflow-y-auto omni-scroll space-y-1">
            {auditLog.slice(0, 20).map((e, i) => (
              <div key={e.id || i} className="font-mono text-[10px] flex flex-wrap gap-2 py-1.5 border-b" style={{ borderColor: 'var(--border)', color: 'var(--textDim)' }}>
                <span style={{ color: 'var(--textFaint)' }}>{e.timestamp ? timeAgo(e.timestamp) : ''}</span>
                <span style={{ color: 'var(--text)' }}>{e.symbol || e.type || ''}</span>
                <span className="truncate">{e.reason || e.message || e.action || ''}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}


function AnalysisTab({ mode, signals, prices, quotes, analysisLive }) {
  const live = mode === 'live';
  const list = Array.isArray(signals) ? signals : [];
  const bySym = useMemo(() => {
    const map = {};
    for (const s of list) {
      if (!s?.symbol) continue;
      const prev = map[s.symbol];
      if (!prev || (s.timestamp || 0) > (prev.timestamp || 0)) map[s.symbol] = s;
    }
    return map;
  }, [list]);

  if (!live) {
    return (
      <div className="p-3 w-full">
        <div className="omni-panel p-4">
          <SectionHeader icon={Layers} title="Radar" />
          <WaitingForBackend height={160} label="Connecting…" />
        </div>
      </div>
    );
  }

  return (
    <div className="p-3 w-full space-y-3">
      <SectionHeader
        icon={Radio}
        title="Radar"
        sub={analysisLive ? `${analysisLive.symbol} ${analysisLive.timeframe}` : ''}
      />
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {SYMBOLS.map((sym) => {
          const s = bySym[sym];
          const q = quotes?.[sym];
          const px = q?.bid ?? q?.price ?? prices?.[sym];
          const act = s ? String(s.action).toUpperCase() : '—';
          const isFire = act === 'BUY' || act === 'SELL' || act === 'LONG' || act === 'SHORT';
          const isWait = act === 'WAIT';
          const color = isFire ? 'var(--emerald)' : isWait ? 'var(--gold)' : 'var(--textFaint)';
          return (
            <div key={sym} className="omni-panel2 p-3">
              <div className="flex items-center justify-between font-mono text-[12px]">
                <span style={{ color: 'var(--text)' }}>{symLabel(sym)}</span>
                <span style={{ color, fontWeight: 700 }}>{isFire ? act : isWait ? 'WAIT' : '—'}</span>
              </div>
              <div className="font-mono text-[11px] mt-1 tabular-nums" style={{ color: 'var(--textDim)' }}>
                {px != null ? fmtPrice(sym, px) : '—'}
              </div>
              {s && (
                <div className="font-mono text-[10px] mt-1" style={{ color: 'var(--textFaint)' }}>
                  {s.timeframe || ''} · {signalScore(s) || '—'}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

function DeskTab() { return null; }

const PWA_DONE_KEY = 'omnicee_pwa_done';
const PWA_DISMISS_KEY = 'omnicee_pwa_dismissed';

function isStandalonePwa() {
  try {
    if (window.matchMedia('(display-mode: standalone)').matches) return true;
    if (window.matchMedia('(display-mode: minimal-ui)').matches) return true;
    if (window.navigator.standalone === true) return true; // iOS Safari
  } catch (_) {}
  return false;
}

function markPwaDone() {
  try { localStorage.setItem(PWA_DONE_KEY, '1'); } catch (_) {}
}

function markPwaDismissed() {
  try { localStorage.setItem(PWA_DISMISS_KEY, String(Date.now())); } catch (_) {}
}

function isPwaFinished() {
  try {
    // After user deletes the installed app they open the site in the browser again —
    // clear stale "done" so Install can work once more.
    if (!isStandalonePwa()) {
      try { localStorage.removeItem(PWA_DONE_KEY); } catch (_) {}
    } else {
      return true;
    }
    // Only hide after explicit "Later" for this browser session period (7 days)
    const dismissedAt = Number(localStorage.getItem(PWA_DISMISS_KEY) || 0);
    if (dismissedAt && Date.now() - dismissedAt < 7 * 86400000) return true;
  } catch (_) {}
  return false;
}

function isMobileDevice() {
  try {
    if (navigator.userAgentData?.mobile) return true;
  } catch (_) {}
  const ua = navigator.userAgent || '';
  return /Android|iPhone|iPad|iPod|Mobile/i.test(ua)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

function isIosSafari() {
  const ua = navigator.userAgent || '';
  const iOS = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const webkit = /WebKit/.test(ua);
  const notOther = !/CriOS|FxiOS|EdgiOS|OPiOS/.test(ua);
  return iOS && webkit && notOther;
}

/**
 * PC Chrome/Edge: do not steal beforeinstallprompt — address-bar install icon stays.
 * Phone after login: one-shot banner; after install or dismiss it never returns.
 */
function InstallBanner({ installEvt, onInstalled, loggedIn }) {
  const [iosHelp, setIosHelp] = useState(false);
  const [hidden, setHidden] = useState(() => isStandalonePwa() || isPwaFinished());

  useEffect(() => {
    if (isStandalonePwa()) {
      markPwaDone();
      setHidden(true);
    }
  }, []);

  if (!loggedIn) return null;
  if (hidden || isStandalonePwa() || isPwaFinished()) return null;

  const finishForever = () => {
    markPwaDone();
    setHidden(true);
    onInstalled?.();
  };

  const dismissForever = () => {
    markPwaDismissed();
    setHidden(true);
  };

  const onInstallClick = async () => {
    if (installEvt?.prompt) {
      try {
        await installEvt.prompt();
        const choice = await installEvt.userChoice;
        // Accepted or dismissed browser UI — never nag again
        if (choice?.outcome === 'accepted') finishForever();
        else dismissForever();
      } catch (_) {
        dismissForever();
      }
      return;
    }
    setIosHelp(true);
  };

  return (
    <div className="px-2 pt-2">
      <div className="flex items-center gap-3 px-3 py-2 rounded-xl" style={{ border: '1px solid var(--border)', background: 'var(--panel)' }}>
        <Download size={16} style={{ color: 'var(--textDim)', flex: 'none' }} aria-hidden="true" />
        <div className="flex-1 min-w-0 text-[14px] font-semibold" style={{ color: 'var(--text)' }}>
          Install Omnicee on this device
          <div className="text-[12.5px] font-normal omni-hide-xs" style={{ color: 'var(--textDim)' }}>
            {installEvt
              ? 'Adds a home screen icon and opens instantly.'
              : isIosSafari()
                ? 'On iPhone: tap Share, then Add to Home Screen.'
                : 'Use the install icon in the address bar, or the browser menu.'}
          </div>
        </div>
        <button
          type="button"
          onClick={onInstallClick}
          className="text-[13px] px-3 py-1.5 rounded-lg font-semibold"
          style={{ background: 'var(--panel2)', color: 'var(--brass)', border: '1px solid var(--borderBright)' }}
        >
          {installEvt ? 'Install' : isIosSafari() ? 'How to add' : 'Install'}
        </button>
        <button
          type="button"
          onClick={dismissForever}
          className="text-[13px] px-2 py-1.5 rounded-lg"
          style={{ color: 'var(--textDim)' }}
        >
          Not now
        </button>
      </div>
      {iosHelp && (
        <div className="omni-panel2 mt-1 px-3 py-2 font-mono text-[10px] space-y-1" style={{ color: 'var(--textDim)' }}>
          <div style={{ color: 'var(--text)' }}>Desktop Chrome / Edge</div>
          <div>1. Open the site in <b>Chrome</b> or <b>Edge</b> (not a private window)</div>
          <div>2. Look for the <b>install icon</b> on the right side of the address bar</div>
          <div>3. Or menu (⋮) → <b>Install OMNICEE</b> / <b>Apps → Install this site as an app</b></div>
          <div>4. Stay on the page ~20 seconds after login, then try again</div>
          <div className="pt-2" style={{ color: 'var(--text)' }}>Phone</div>
          <div>iPhone Safari: Share → Add to Home Screen</div>
          <div>Android Chrome: menu → Install app</div>
          <button
            type="button"
            className="mt-2 font-mono text-[10px] px-2 py-1 rounded"
            style={{ background: 'var(--emerald)', color: 'var(--inkOnAccent)' }}
            onClick={finishForever}
          >
            I installed it — hide this
          </button>
        </div>
      )}
    </div>
  );
}


class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }
  static getDerivedStateFromError(error) {
    return { error };
  }
  componentDidCatch(error, info) {
    try { console.error('[OMNICEE]', this.props.label || 'UI', error, info); } catch (_) {}
  }
  render() {
    if (this.state.error) {
      const msg = this.state.error?.message || String(this.state.error);
      return (
        <div className="omni-panel p-4 m-2" role="alert">
          <div className="font-mono text-[12px]" style={{ color: 'var(--gold)' }}>{this.props.label || 'Panel'} failed to render</div>
          <div className="font-mono text-[11px] mt-1" style={{ color: 'var(--textDim)' }}>{msg}</div>
          <button
            type="button"
            className="omni-chip mt-3 px-3 py-2 font-mono text-[11px] rounded min-h-[40px]"
            style={{ background: 'var(--emerald)', color: 'var(--inkOnAccent)' }}
            onClick={() => this.setState({ error: null })}
          >
            Retry
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

class AppErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }
  static getDerivedStateFromError(error) {
    return { error };
  }
  componentDidCatch(error, info) {
    try { console.error('[OMNICEE] UI crash after login:', error, info); } catch (_) {}
  }
  render() {
    if (this.state.error) {
      const msg = this.state.error?.message || String(this.state.error);
      return (
        <div style={{ minHeight: '100vh', background: '#05070a', color: '#eef2f7', padding: 24, fontFamily: 'monospace' }}>
          <div style={{ maxWidth: 520, margin: '40px auto', border: '1px solid #1c232d', borderRadius: 12, padding: 20, background: '#0b0f14' }}>
            <div style={{ color: '#f0b429', marginBottom: 8, fontWeight: 700 }}>OMNICEE hit a display error</div>
            <div style={{ color: '#8b9bb0', fontSize: 12, marginBottom: 12 }}>{msg}</div>
            <button
              type="button"
              onClick={() => { this.setState({ error: null }); try { window.location.reload(); } catch (_) {} }}
              style={{ background: '#1fe3a8', color: '#05070a', border: 0, padding: '8px 14px', borderRadius: 8, fontWeight: 700, cursor: 'pointer' }}
            >
              Reload dashboard
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

/* ── App shell ──────────────────────────────────────────────────────── */
function SignalToast({ toast, onDismiss }) {
  if (!toast) return null;
  const buy = toast.action === 'BUY';
  return (
    <div role="alert" className="fixed z-[10000] left-1/2 -translate-x-1/2 top-3 max-w-[min(420px,94vw)] w-full px-3">
      <div className="omni-panel px-4 py-3 flex items-start gap-3" style={{ borderColor: buy ? 'rgba(52,211,153,0.55)' : 'rgba(248,113,113,0.55)', boxShadow: '0 12px 40px rgba(0,0,0,0.45)' }}>
        <div className="font-mono text-[11px] uppercase tracking-wider mt-0.5" style={{ color: buy ? 'var(--emerald)' : 'var(--coral)' }}>{toast.action}</div>
        <div className="flex-1 min-w-0">
          <div className="font-display text-[13px] tracking-wider" style={{ color: 'var(--text)' }}>{toast.symbol} · {toast.timeframe || 'H1'}</div>
          <div className="font-mono text-[11px] mt-0.5" style={{ color: 'var(--textDim)' }}>Score {toast.score != null ? Math.round(Number(toast.score)) : '—'} · live signal</div>
        </div>
        <button type="button" onClick={onDismiss} className="font-mono text-[10px] px-2 py-1 rounded" style={{ color: 'var(--textFaint)', border: '1px solid var(--border)' }}>DISMISS</button>
      </div>
    </div>
  );
}

export default function OmniceeDashboard() {
  const [activeTab, setActiveTab] = useState(() => {
    try {
      const tab = new URLSearchParams(window.location.search).get('tab');
      if (tab && ['DASH', 'CHARTS', 'SCAN', 'SIGNALS', 'ANALYSIS', 'NEWS', 'MONITOR'].includes(tab)) return tab;
    } catch (_) {}
    return 'DASH';
  });
  const [installEvt, setInstallEvt] = useState(null);
  const [user, setUser] = useState(() => getSession());
  const [soundOn, setSoundOn] = useState(() => loadSoundPref());
  const [theme, setTheme] = useState(() => loadTheme());
  const [chartSymbol, setChartSymbol] = useState('XAUUSD');
  const toggleSound = useCallback(() => {
    setSoundOn(prev => {
      const next = !prev;
      saveSoundPref(next);
      return next;
    });
  }, []);
  const toggleTheme = useCallback(() => {
    setTheme(prev => {
      const next = prev === 'light' ? 'dark' : 'light';
      saveTheme(next);
      return next;
    });
  }, []);
  const openChart = useCallback((sym) => {
    if (sym && SYMBOLS.includes(sym)) setChartSymbol(sym);
    setActiveTab('CHARTS');
  }, []);
  useEffect(() => {
    try {
      document.documentElement.setAttribute('data-theme', theme);
      document.documentElement.style.colorScheme = theme;
      document.body.style.background = theme === 'light' ? '#eef2f7' : '#0b1220';
      document.body.style.color = theme === 'light' ? '#0f172a' : '#f1f5f9';
    } catch (_) {}
  }, [theme]);
  // Session wiped by omniFetch 401 → drop to LoginGate instead of infinite loading
  useEffect(() => {
    const onAuthRequired = () => setUser(null);
    window.addEventListener('omnicee:auth-required', onAuthRequired);
    return () => window.removeEventListener('omnicee:auth-required', onAuthRequired);
  }, []);
  useEffect(() => {
    // If already running as installed app, never show install UI again
    if (isStandalonePwa()) markPwaDone();

    const onPrompt = (e) => {
      // Capture so our Install button works after user deleted the app.
      // Chrome still shows address-bar icon in many versions even with preventDefault.
      e.preventDefault();
      if (!isPwaFinished()) setInstallEvt(e);
    };
    const onInstalled = () => {
      markPwaDone();
      setInstallEvt(null);
    };
    window.addEventListener('beforeinstallprompt', onPrompt);
    window.addEventListener('appinstalled', onInstalled);
    return () => {
      window.removeEventListener('beforeinstallprompt', onPrompt);
      window.removeEventListener('appinstalled', onInstalled);
    };
  }, []);
  // authKey: restart polling and the socket the moment a session exists. Without it both
  // started before login (rejected), then waited for the next 20 s tick / never upgraded to push.
  const feed = useLiveFeed(user?.token || null);

  // MUST stay above any conditional return — React crashes (blank screen after login)
  // if hook count changes between "logged out" and "logged in" renders.
  const handleCommand = useCallback((raw) => {
    const val = raw.toUpperCase();
    const tab = TABS.find(t => t.key === val || t.label.toUpperCase() === val);
    if (tab) { setActiveTab(tab.key); return; }
    if (SYMBOLS.includes(val)) { openChart(val); return; }
  }, [openChart]);

  const handleLogout = useCallback(async () => {
    try {
      await fetch(API_BASE + '/api/auth/email/logout', {
        method: 'POST',
        headers: authHeaders(),
      });
    } catch (_) { /* local clear is enough */ }
    setSession(null);
    setUser(null);
  }, []);

  if (!user) {
    return (
      <>
        <ThemeStyle />
        <div className="omni-root" data-theme={theme} style={{ minHeight: '100dvh' }}>
          <LoginGate onAuthed={(u) => setUser(u)} theme={theme} onToggleTheme={toggleTheme} />
        </div>
      </>
    );
  }

  const priceCount = Object.values(feed.quotes || {}).filter((q) => Number.isFinite(q?.price) || Number.isFinite(q?.bid)).length
    + Object.values(feed.prices || {}).filter((p) => Number.isFinite(p)).length;
  const pricesDead = !feed.wakingBackend && feed.mode === 'live' && priceCount === 0;

  return (
    <AppErrorBoundary>
    <div className={`omni-root text-sm${activeTab === 'CHARTS' ? ' is-charts' : ''}`} data-theme={theme} style={{ minHeight: '100dvh', background: 'var(--void)', color: 'var(--text)' }}>
      <ThemeStyle />
      {feed.signalToast ? <SignalToast toast={feed.signalToast} onDismiss={feed.dismissSignalToast} /> : null}
      <TopBar
        now={feed.now || Date.now()}
        mode={feed.mode || 'live'}
        socketLive={!!feed.socketLive}
        analysisLive={feed.analysisLive}
        wakingBackend={!!feed.wakingBackend}
        onCommand={handleCommand}
        soundOn={soundOn}
        onToggleSound={toggleSound}
        userEmail={user?.email}
        onLogout={handleLogout}
        theme={theme}
        onToggleTheme={toggleTheme}
      />
      <InstallBanner installEvt={installEvt} loggedIn={!!user} onInstalled={() => setInstallEvt(null)} />
      {feed.wakingBackend && (
        <div className="px-4 py-2 font-mono text-[11px] border-b" style={{ borderColor: 'var(--border)', color: 'var(--gold)', background: 'var(--panel2)' }}>
          {feed.wakeAttempts > 10
            ? `Still waking the server up (attempt ${feed.wakeAttempts}) — free hosting can take a couple minutes after being idle. Not stuck, still retrying.`
            : 'Connecting to server… prices and signals appear when the backend is awake (can take up to a minute on free hosting).'}
        </div>
      )}
      {pricesDead && (
        <div className="px-4 py-2 font-mono text-[11px] border-b" style={{ borderColor: 'var(--coral)', color: 'var(--coral)', background: 'rgba(255,84,112,0.08)' }}>
          No live prices. TradingView quotes load after the server wakes. Attach OmniceeEA in MT5 for broker-true gold/FX.
        </div>
      )}
      {feed.eaAuthIssue && (
        <div className="px-4 py-2 font-mono text-[11px] border-b" style={{ borderColor: 'var(--border)', color: 'var(--coral)', background: 'var(--panel2)' }}>
          MT5 EA is being rejected by the server ({feed.eaAuthIssue.failures} failed attempts) — chart and prices are running on Deriv only.
          Your EA's secret likely doesn't match this deployment's EA_SECRET. Recompile mt5/OmniceeEA.mq5 and re-enter the secret in the EA's Inputs tab in MT5.
        </div>
      )}
      <TickerTape prices={feed.prices || {}} changes={feed.changes || {}} flash={feed.flash || {}} quotes={feed.quotes || {}} />
      <div className="flex flex-col flex-1 min-h-0" style={{ minHeight: 0 }}>
        <div className="omni-main omni-scroll">
          <ErrorBoundary key={activeTab} label={activeTab}>
            {activeTab === 'DASH' && <ScannerStrip fetcher={omniFetch} onOpen={() => setActiveTab('SCAN')} />}
            {activeTab === 'SCAN' && <ScannerTab fetcher={omniFetch} symbols={SYMBOLS} theme={theme} initialSymbol={chartSymbol} now={feed.now} />}
            {activeTab === 'DASH' && (
              <DecisionDesk
                symbols={SYMBOLS} labelOf={symLabel} fmtPrice={fmtPrice} fmtPct={fmtPct}
                auditLog={feed.auditLog} signals={feed.signals} quotes={feed.quotes} prices={feed.prices} changes={feed.changes}
                engine={feed.engineHealth} feedHealth={feed.feedHealth} accountBalance={feed.accountBalance}
                deskBrief={feed.deskBrief} calendar={feed.calendar} now={feed.now || Date.now()}
                onOpenChart={openChart}
              />
            )}
            {activeTab === 'CHARTS' && <ChartsTab quotes={feed.quotes} mode={feed.mode} signals={feed.signals} theme={theme} chartSymbol={chartSymbol} onSymbolChange={setChartSymbol} />}
            {activeTab === 'OPPS' && (
              <OpportunitiesTab opportunities={feed.opportunities} mode={feed.mode} onOpenChart={openChart} />
            )}
            {activeTab === 'SIGNALS' && (
              <SignalsTab signals={feed.signals} prices={feed.prices} quotes={feed.quotes} analysisLive={feed.analysisLive} socketLive={feed.socketLive} mode={feed.mode} onOpenChart={openChart} />
            )}
            {activeTab === 'NEWS' && <NewsTab news={feed.news} mode={feed.mode} />}
            {activeTab === 'ANALYSIS' && (
              <AnalysisTab mode={feed.mode} signals={feed.signals} prices={feed.prices} quotes={feed.quotes} analysisLive={feed.analysisLive} />
            )}
            {activeTab === 'MONITOR' && (
              <MonitorTab auditLog={feed.auditLog} uptimeSec={feed.uptimeSec} mode={feed.mode} fetchErrors={feed.fetchErrors} analysisLive={feed.analysisLive} socketLive={feed.socketLive} />
            )}
          </ErrorBoundary>
        </div>
        <div className="omni-hide-xs flex items-center justify-center gap-2 py-0.5 border-t font-mono text-[8px] uppercase tracking-wider" style={{ borderColor: 'var(--border)', color: 'var(--textFaint)' }}>
          <span>OMNICEE</span><span>·</span><span>Developed by James Yelbert</span>
        </div>
        <NavBar active={activeTab} onSelect={setActiveTab} />
      </div>
    </div>
    </AppErrorBoundary>
  );
}
