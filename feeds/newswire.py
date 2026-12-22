"""News wire: live forex, crypto and macro headlines from many RSS/Atom sources.

Why this exists: the old news tab came from one Yahoo search endpoint ranked by
keyword relevance, so it was thin and never felt live. The wire pulls trade
press (FXStreet, InvestingLive, CoinDesk, Cointelegraph, Decrypt), central bank
releases (Fed, ECB) and Google News searches for each market, merges them,
removes duplicates, and tags every item with

  * category   crypto / forex / commodity / macro / markets
  * markets    which of our symbols it concerns (XAUUSD, BTCUSDT, ...)
  * impact     high / medium / low, from event keywords (CPI, FOMC, hack...)
  * tone       positive / negative / neutral, a plain word count, not a forecast

Every source fails independently; a dead feed is reported in ``sources`` and
the rest still show. Nothing is invented: an item exists only if a feed said so.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

import httpx
from defusedxml import ElementTree as ET

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (compatible; OmniceeNews/2.0; +https://omnicee.onrender.com)"
MAX_AGE_H = 48
MAX_BYTES = 2_000_000
WIRE_TTL_S = 60.0
WIRE_STALE_MAX_S = 1800.0

_G = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="


def _google(q: str) -> str:
    return _G + quote(f"{q} when:1d")


# name, url, default category
SOURCES: list[tuple[str, str, str]] = [
    ("FXStreet", "https://www.fxstreet.com/rss/news", "forex"),
    ("InvestingLive", "https://investinglive.com/feed", "forex"),
    ("Investing.com", "https://www.investing.com/rss/news_1.rss", "forex"),
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/", "crypto"),
    ("Cointelegraph", "https://cointelegraph.com/rss", "crypto"),
    ("Decrypt", "https://decrypt.co/feed", "crypto"),
    ("Federal Reserve", "https://www.federalreserve.gov/feeds/press_monetary.xml", "macro"),
    ("ECB", "https://www.ecb.europa.eu/rss/press.html", "macro"),
    ("News: forex", _google("forex OR EURUSD OR GBPUSD OR USDJPY"), "forex"),
    ("News: gold", _google("gold price"), "commodity"),
    ("News: oil", _google("crude oil prices"), "commodity"),
    ("News: bitcoin", _google("bitcoin"), "crypto"),
    ("News: ethereum", _google("ethereum"), "crypto"),
    ("News: dollar", _google("US dollar index DXY"), "forex"),
    ("News: central banks", _google("Federal Reserve OR ECB OR \"Bank of Japan\" OR \"Bank of England\" interest rates"), "macro"),
]

NOISE_RE = re.compile(r"\b(clip|transcript|podcast|webinar|newsletter|sponsored|promo code|giveaway|horoscope|celebrity)\b", re.I)

CRYPTO_RE = re.compile(r"\b(bitcoin|btc|ethereum|ether|eth|crypto|blockchain|solana|xrp|stablecoin|defi|altcoin|binance|coinbase|etf)\b", re.I)
FOREX_RE = re.compile(r"\b(forex|fx|eur/?usd|gbp/?usd|usd/?jpy|currency|currencies|dollar|dxy|euro|yen|sterling|pound|greenback)\b", re.I)
COMMODITY_RE = re.compile(r"\b(gold|silver|xau|oil|crude|wti|brent|opec|copper|commodit(y|ies))\b", re.I)
MACRO_RE = re.compile(r"\b(fed|fomc|federal reserve|ecb|boj|boe|bank of (japan|england)|central bank|inflation|cpi|ppi|gdp|nfp|payrolls|unemployment|interest rates?|rate (cut|hike|decision)|treasury|yields?|powell|lagarde|ueda|bailey)\b", re.I)

# symbol -> regex of what makes a headline about it
MARKET_TAGS: dict[str, re.Pattern[str]] = {
    "XAUUSD": re.compile(r"\b(gold|xau|bullion)\b", re.I),
    "BTCUSDT": re.compile(r"\b(bitcoin|btc)\b", re.I),
    "ETHUSDT": re.compile(r"\b(ethereum|ether|eth)\b", re.I),
    "USOIL": re.compile(r"\b(oil|crude|wti|brent|opec)\b", re.I),
    "EURUSD": re.compile(r"\b(euro|eur/?usd|ecb|eurozone|lagarde)\b", re.I),
    "GBPUSD": re.compile(r"\b(sterling|pound|gbp/?usd|bank of england|boe|bailey)\b", re.I),
    "USDJPY": re.compile(r"\b(yen|jpy|usd/?jpy|bank of japan|boj|ueda)\b", re.I),
    "UUP": re.compile(r"\b(dollar index|dxy|us dollar|greenback)\b", re.I),
}
# Fed and rates move the dollar and gold whatever the headline names.
MACRO_TO = ("UUP", "XAUUSD")
RATE_RE = re.compile(r"\b(fed|fomc|federal reserve|powell|interest rates?|rate (cut|hike)|cpi|nfp|payrolls)\b", re.I)

HIGH_RE = re.compile(
    r"\b(cpi|nfp|non-?farm|payrolls|fomc|rate (cut|hike|decision)|interest rate|powell|lagarde|ueda|"
    r"inflation|gdp|etf (approv|launch|inflow|outflow)|hack(ed)?|exploit|bankrupt|insolven|sanctions?|war|"
    r"tariffs?|default|halving|liquidat|emergency|plunge|crash|surge|soar|record high|all-time high|ban)\b", re.I)
MED_RE = re.compile(r"\b(forecast|outlook|jobs|retail sales|pmi|treasury|yields?|opec|inventor(y|ies)|regulat|lawsuit|"
                    r"sec\b|rally|slump|rebound|breakout|support|resistance|intervention)\b", re.I)

POS_RE = re.compile(r"\b(surge|soar|rally|rall(ies|ied)|jump|climb|gain|rise|rises|rebound|record high|all-time high|approv|inflow|upgrade|beats?|bullish|recover)\w*", re.I)
NEG_RE = re.compile(r"\b(plunge|crash|slump|tumble|fall|falls|drop|sink|slide|selloff|sell-off|outflow|hack|exploit|ban|lawsuit|downgrade|misses?|bearish|fear|panic|liquidat|default)\w*", re.I)


# ------------------------------------------------------------------- parsing
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _text(el: Any) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def _clean(s: str, limit: int = 260) -> str:
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= limit else s[: limit - 1].rsplit(" ", 1)[0] + "…"


def _when(raw: str) -> int | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


def parse_feed(xml_text: str) -> list[dict[str, Any]]:
    """RSS 2.0 or Atom -> [{title, link, summary, ts, source}]. Unparseable input gives []."""
    try:
        root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        f: dict[str, Any] = {"title": "", "link": "", "summary": "", "ts": None, "source": ""}
        for ch in el:
            t = _local(ch.tag).lower()
            if t == "title":
                f["title"] = _clean(_text(ch), 300)
            elif t == "link":
                f["link"] = (ch.attrib.get("href") or _text(ch)).strip()
            elif t in ("description", "summary", "content"):
                f["summary"] = f["summary"] or _clean(_text(ch))
            elif t in ("pubdate", "published", "updated", "date"):
                f["ts"] = f["ts"] or _when(_text(ch))
            elif t == "source":
                f["source"] = _clean(_text(ch), 60)
        if f["title"] and f["link"]:
            out.append(f)
    return out


# ----------------------------------------------------------------- tagging
def _category(text: str, default: str) -> str:
    if CRYPTO_RE.search(text) and not COMMODITY_RE.search(text):
        return "crypto"
    if MACRO_RE.search(text):
        return "macro"
    if COMMODITY_RE.search(text):
        return "commodity"
    if FOREX_RE.search(text):
        return "forex"
    return default


def tag_markets(text: str) -> list[str]:
    tags = [sym for sym, rx in MARKET_TAGS.items() if rx.search(text)]
    if RATE_RE.search(text):
        tags += [s for s in MACRO_TO if s not in tags]
    return tags


def _impact(text: str) -> str:
    if HIGH_RE.search(text):
        return "high"
    return "medium" if MED_RE.search(text) else "low"


def _tone(text: str) -> str:
    pos, neg = len(POS_RE.findall(text)), len(NEG_RE.findall(text))
    return "positive" if pos > neg else "negative" if neg > pos else "neutral"


def build_item(raw: dict[str, Any], source: str, default_cat: str, now_ms: int) -> dict[str, Any] | None:
    title = raw["title"]
    publisher = raw.get("source") or ""
    # Google News appends " - Publisher" to every title.
    if source.startswith("News:") and " - " in title:
        head, _, tail = title.rpartition(" - ")
        title, publisher = head.strip(), publisher or tail.strip()
    if not title or NOISE_RE.search(title):
        return None
    ts = raw.get("ts") or now_ms
    if ts > now_ms + 3_600_000:  # a feed with a clock in the future is wrong, not breaking
        ts = now_ms
    if now_ms - ts > MAX_AGE_H * 3_600_000:
        return None
    text = f"{title} {raw.get('summary', '')}"
    markets = tag_markets(text)
    category = _category(text, default_cat)
    if not (markets or CRYPTO_RE.search(text) or FOREX_RE.search(text) or MACRO_RE.search(text) or COMMODITY_RE.search(text)):
        return None
    impact = _impact(title)
    age_h = max(0.0, (now_ms - ts) / 3_600_000)
    score = {"high": 6, "medium": 3, "low": 0}[impact] + (4 if age_h < 1 else 2 if age_h < 6 else 0) + min(len(markets), 3)
    return {
        "id": hashlib.sha1(re.sub(r"\W+", "", title.lower())[:90].encode(), usedforsecurity=False).hexdigest()[:12],
        "headline": title, "summary": raw.get("summary", ""), "source": publisher or source.replace("News: ", ""),
        "feed": source, "url": raw["link"], "datetime": int(ts), "category": category,
        "markets": markets, "symbol": markets[0] if markets else None,
        "impact": impact, "tone": _tone(text), "score": score,
    }


def merge_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per story: first by headline fingerprint, keeping the richest copy."""
    best: dict[str, dict[str, Any]] = {}
    for it in items:
        cur = best.get(it["id"])
        if cur is None or (len(it["summary"]), it["datetime"]) > (len(cur["summary"]), cur["datetime"]):
            best[it["id"]] = it
    return sorted(best.values(), key=lambda x: -x["datetime"])


# ------------------------------------------------------------------ fetching
async def _get(client: httpx.AsyncClient, url: str) -> str:
    async with client.stream("GET", url) as r:
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}")
        buf = bytearray()
        async for chunk in r.aiter_bytes():
            buf += chunk
            if len(buf) > MAX_BYTES:
                break
        return bytes(buf).decode(r.encoding or "utf-8", errors="replace")


async def _one(client: httpx.AsyncClient, sem: asyncio.Semaphore, name: str, url: str, cat: str,
               now_ms: int) -> tuple[str, list[dict[str, Any]], str | None]:
    async with sem:
        try:
            raw = parse_feed(await _get(client, url))
            if not raw:
                return name, [], "no items"
            items = [it for r in raw if (it := build_item(r, name, cat, now_ms))]
            return name, items, None
        except Exception as exc:
            return name, [], str(exc)[:80]


_cache: tuple[float, dict[str, Any]] | None = None
_last_good: tuple[float, dict[str, Any]] | None = None
_inflight: asyncio.Task[dict[str, Any]] | None = None


def reset_wire_cache() -> None:
    global _cache, _last_good, _inflight
    _cache = _last_good = _inflight = None


async def _refresh() -> dict[str, Any]:
    global _cache, _last_good
    now_ms = int(time.time() * 1000)
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient(timeout=10, follow_redirects=True, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/atom+xml, text/xml, */*"}) as client:
        results = await asyncio.gather(*(_one(client, sem, n, u, c, now_ms) for n, u, c in SOURCES))
    items = merge_items([it for _, its, _ in results for it in its])
    sources = {n: {"ok": err is None, "count": len(its), **({"error": err} if err else {})} for n, its, err in results}
    live = sum(1 for s in sources.values() if s["ok"])
    out = {"items": items, "sources": sources, "liveSources": live, "totalSources": len(sources), "asOf": now_ms}
    now = time.monotonic()
    if items:
        _cache = (now + WIRE_TTL_S, out)
        _last_good = (now, out)
        return out
    log.warning("news wire came back empty (%d/%d sources ok)", live, len(sources))
    if _last_good and now - _last_good[0] < WIRE_STALE_MAX_S:
        _cache = (now + 15, _last_good[1])
        return {**_last_good[1], "stale": True}
    _cache = (now + 15, out)
    return out


async def fetch_wire() -> dict[str, Any]:
    """Cached, single-flight. Safe to call from every request."""
    global _inflight
    if _cache and time.monotonic() < _cache[0]:
        return _cache[1]
    if _inflight is None or _inflight.done():
        task = asyncio.get_running_loop().create_task(_refresh())
        _inflight = task
    return await asyncio.shield(_inflight)
