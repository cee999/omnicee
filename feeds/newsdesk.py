"""News desk: a multi-source, de-duplicated, impact-ranked market news engine.

Why it exists: the old news path was a single upstream (Yahoo search) that is routinely blocked from
cloud hosts, with no notion of how much a headline matters, which of OUR markets it touches, or whether
five outlets are reporting the same event. This module fixes all four:

  * many independent sources (RSS/Atom, JSON APIs, Finnhub when a key exists) polled on their own
    cadence; one failing source never affects the others and its health is reported;
  * every headline is enriched: markets affected, category, tags, impact (0-100 -> HIGH/MED/LOW) and
    headline tone (lexicon based, negation aware);
  * reports of the same event from different outlets are clustered into ONE story with all its sources
    (multi-source confirmation is itself a ranking signal);
  * a per-market "news pulse" (volume + tone over the last hours) and a breaking list.

Honesty notes. Tone is a property of the HEADLINE WORDS, not a price forecast, and it is only ever shown
as such. Impact is a transparent keyword/source model, not a prediction of magnitude.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from defusedxml import (
    ElementTree as ET,  # hardened parser: refuses entity expansion and external entities
)

from .base import FeedStats

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (compatible; OMNICEE-NewsDesk/1.0)"
MAX_BODY = 2_000_000
MAX_ITEMS_PER_FEED = 60
STORY_TTL_MS = 36 * 3600_000
MAX_STORIES = 600
CLUSTER_WINDOW_MS = 18 * 3600_000
CLUSTER_JACCARD = 0.5
CLUSTER_MIN_SHARED = 3


# --------------------------------------------------------------------- sources
@dataclass(frozen=True)
class Source:
    id: str
    name: str
    kind: str                 # rss | cryptocompare | finnhub | yahoo
    url: str = ""
    focus: str = "markets"    # crypto | forex | macro | markets
    trust: float = 0.6        # 0..1, feeds the impact score and headline selection
    interval_s: int = 90


DEFAULT_SOURCES: tuple[Source, ...] = (
    Source("fed", "Federal Reserve", "rss", "https://www.federalreserve.gov/feeds/press_all.xml", "macro", 1.0, 300),
    Source("ecb", "ECB", "rss", "https://www.ecb.europa.eu/rss/press.xml", "macro", 1.0, 300),
    Source("fxstreet", "FXStreet", "rss", "https://www.fxstreet.com/rss/news", "forex", 0.7, 90),
    Source("forexlive", "ForexLive", "rss", "https://www.forexlive.com/feed/news", "forex", 0.75, 60),
    Source("cnbc", "CNBC", "rss", "https://www.cnbc.com/id/10000664/device/rss/rss.html", "markets", 0.8, 120),
    Source("marketwatch", "MarketWatch", "rss", "https://feeds.content.dowjones.io/public/rss/mw_topstories", "markets", 0.75, 120),
    Source("coindesk", "CoinDesk", "rss", "https://www.coindesk.com/arc/outboundfeeds/rss/", "crypto", 0.8, 90),
    Source("cointelegraph", "Cointelegraph", "rss", "https://cointelegraph.com/rss", "crypto", 0.65, 90),
    Source("decrypt", "Decrypt", "rss", "https://decrypt.co/feed", "crypto", 0.65, 120),
    Source("cryptocompare", "CryptoCompare", "cryptocompare", "https://min-api.cryptocompare.com/data/v2/news/?lang=EN", "crypto", 0.6, 90),
    Source("yahoo", "Yahoo Finance", "yahoo", "", "markets", 0.55, 180),
)


def wire_sources(existing: tuple[Source, ...] | list[Source] = DEFAULT_SOURCES) -> list[Source]:
    """Add the curated feeds from ``feeds.newswire`` (Google News per market, Investing.com, ...) that the
    desk does not already poll, so both modules share ONE list of URLs rather than drifting apart."""
    from .newswire import SOURCES as WIRE  # late import keeps newsdesk importable on its own

    have = {s.url for s in existing}
    out: list[Source] = []
    for i, (name, url, cat) in enumerate(WIRE):
        if url in have:
            continue
        gn = "news.google.com" in url
        out.append(Source(f"{'gn' if gn else 'wire'}{i}", name, "rss", url, cat if cat in ("crypto", "forex", "macro") else "markets",
                          0.5 if gn else 0.6, 180 if gn else 120))
    return out


_GN_SUFFIX = re.compile(r"^(?P<title>.+?)\s+-\s+(?P<outlet>[^-]{2,40})$")


def split_outlet(title: str) -> tuple[str, str | None]:
    """Google News appends ' - Outlet' to titles. Returns (clean title, outlet)."""
    m = _GN_SUFFIX.match(title)
    return (m["title"].strip(), m["outlet"].strip()) if m else (title, None)


def finnhub_sources(api_key: str) -> list[Source]:
    """Finnhub's news API is reliable from cloud hosts; one request per category."""
    if not api_key:
        return []
    return [Source(f"finnhub-{c}", f"Finnhub {c.title()}", "finnhub",
                   f"https://finnhub.io/api/v1/news?category={c}&token={api_key}", f, 0.8, 120)
            for c, f in (("forex", "forex"), ("crypto", "crypto"), ("general", "markets"))]


def extra_sources(csv: str) -> list[Source]:
    out: list[Source] = []
    for i, url in enumerate(u.strip() for u in (csv or "").split(",")):
        if url.startswith(("http://", "https://")):
            out.append(Source(f"extra{i}", re.sub(r"^https?://(www\.)?", "", url).split("/")[0], "rss", url, "markets", 0.55, 120))
    return out


# --------------------------------------------------------------------- parsing
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def _clean(text: str | None, limit: int = 400) -> str:
    if not text:
        return ""
    return _WS.sub(" ", html.unescape(_TAG.sub(" ", text))).strip()[:limit]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _parse_time_ms(raw: str | None, now_ms: int) -> int:
    """RFC-822 or ISO-8601 -> epoch ms. Unparseable -> now; implausible future -> now."""
    if raw:
        raw = raw.strip()
        dt = None
        try:
            dt = parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError):
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                dt = None
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            ms = int(dt.timestamp() * 1000)
            return min(ms, now_ms) if ms > now_ms + 600_000 else ms
    return now_ms


def parse_feed(data: bytes, now_ms: int | None = None) -> list[dict[str, Any]]:
    """RSS 2.0 / Atom -> [{title, link, summary, published_ms}]. Hostile-input safe:
    oversize bodies and any DTD / entity declaration (XML bombs, XXE) are refused outright."""
    now_ms = now_ms or int(time.time() * 1000)
    if len(data) > MAX_BODY:
        raise ValueError("feed too large")
    low = data[:50_000].lower()
    if b"<!doctype" in low or b"<!entity" in low:
        raise ValueError("DTD/entity declarations are not accepted")
    root = ET.fromstring(data)
    out: list[dict[str, Any]] = []
    for node in root.iter():
        if _local(node.tag) not in ("item", "entry"):
            continue
        f: dict[str, str] = {}
        link = ""
        for ch in node:
            k = _local(ch.tag)
            if k == "link":
                href = ch.attrib.get("href")
                if href and ch.attrib.get("rel", "alternate") == "alternate":
                    link = link or href
                elif ch.text and ch.text.strip():
                    link = link or ch.text.strip()
            elif k in ("title", "description", "summary", "content", "pubdate", "published", "updated", "date"):
                f.setdefault(k, "".join(ch.itertext()))
        title = _clean(f.get("title"), 300)
        if not title:
            continue
        out.append({"title": title, "link": link, "image": _item_image(node), "summary": _clean(f.get("description") or f.get("summary") or f.get("content")),
                    "published_ms": _parse_time_ms(f.get("pubdate") or f.get("published") or f.get("updated") or f.get("date"), now_ms)})
        if len(out) >= MAX_ITEMS_PER_FEED:
            break
    return out


_IMG_TAG = re.compile(r"""<img[^>]+?src=["'](https://[^"']+)["']""", re.I)


def _https(url: Any) -> str:
    """The URL if it is a plain https link of sane length, else "" (no mixed content, no data: URIs)."""
    u = html.unescape(str(url or "")).strip()
    return u if u.startswith("https://") and len(u) <= 1000 else ""


def _item_image(node: Any) -> str:
    """A story picture from media:content / media:thumbnail / enclosure, else the first <img> in the body."""
    bodies: list[str] = []
    for el in node.iter():
        tag = _local(el.tag)
        url = _https(el.attrib.get("url"))
        kind = f"{el.attrib.get('type', '')} {el.attrib.get('medium', '')}".lower()
        is_picture = "image" in kind or bool(re.search(r"\.(jpe?g|png|webp|gif)(\?|$)", url, re.I))
        if url and (tag == "thumbnail" or (tag in ("content", "enclosure") and is_picture)):
            return url
        if tag in ("description", "summary", "content", "encoded"):
            bodies.append("".join(el.itertext()))
    for body in bodies:
        m = _IMG_TAG.search(body)
        # 1x1 tracking pixels are not pictures
        if m and not re.search(r"pixel|feedburner|/track", m[1], re.I):
            return _https(m[1])
    return ""


# ------------------------------------------------------------------ enrichment
ASSET_PATTERNS: dict[str, re.Pattern[str]] = {k: re.compile(v, re.I) for k, v in {
    "EURUSD": r"\beur/?usd\b|\beuro\b|\becb\b|lagarde|eurozone|euro area|\bbund\b",
    "GBPUSD": r"\bgbp/?usd\b|\bsterling\b|\bpound\b|\bboe\b|bank of england|\bbailey\b|\bgilts?\b",
    "USDJPY": r"\busd/?jpy\b|\byen\b|\bjpy\b|\bboj\b|bank of japan|\bueda\b",
    "XAUUSD": r"\bgold\b|\bxau\b|bullion",
    "USOIL": r"\boil\b|\bcrude\b|\bwti\b|\bbrent\b|\bopec\b",
    "UUP": r"\bdollar\b|\bdxy\b|usd index|greenback|\bfed\b|\bfomc\b|powell|treasury yield|\bnfp\b|payrolls?|\bcpi\b",
    "BTCUSDT": r"\bbitcoin\b|\bbtc\b|spot bitcoin|microstrategy|\bhalving\b",
    "ETHUSDT": r"\bethereum\b|\bether\b|\beth\b|\bstaking\b|layer[- ]?2|vitalik",
}.items()}
CRYPTO_RE = re.compile(r"\bcrypto|\bbitcoin\b|\bbtc\b|\bethereum\b|\beth\b|blockchain|stablecoin|\bsolana\b|\bxrp\b|defi|altcoin|binance|coinbase", re.I)
FOREX_RE = re.compile(r"\bforex\b|\bfx\b|currency|currencies|\bdollar\b|\beuro\b|\byen\b|sterling|\bpound\b|eur/usd|gbp/usd|usd/jpy", re.I)
COMMODITY_RE = re.compile(r"\bgold\b|\bsilver\b|\boil\b|\bcrude\b|\bopec\b|\bcopper\b|commodit", re.I)
MACRO_RE = re.compile(r"federal reserve|\bfed\b|\bfomc\b|inflation|\bcpi\b|\bgdp\b|unemployment|central bank|interest rate|payroll|\becb\b|\bboe\b|\bboj\b", re.I)

TAGS: tuple[tuple[str, re.Pattern[str]], ...] = tuple((t, re.compile(p, re.I)) for t, p in (
    ("central_bank", r"\bfed\b|fomc|powell|\becb\b|lagarde|\bboe\b|\bboj\b|central bank|rate (decision|hike|cut)"),
    ("inflation", r"inflation|\bcpi\b|\bppi\b|\bpce\b"),
    ("jobs", r"payrolls?|\bnfp\b|jobless|unemployment|employment"),
    ("regulation", r"\bsec\b|regulat\w+|lawsuit|sues|\bban(s|ned)?\b|\bcftc\b|\bmica\b|compliance"),
    ("security", r"\bhack(ed|s)?\b|exploit(ed)?|breach|stolen|rug ?pull"),
    ("etf", r"\betf\b|\betfs\b"),
    ("geopolitics", r"\bwar\b|sanction\w*|invasion|missile|tariff|election|conflict"),
    ("liquidations", r"liquidat\w+"),
))

IMPACT_RULES: tuple[tuple[re.Pattern[str], int], ...] = tuple((re.compile(p, re.I), w) for p, w in (
    (r"rate (decision|hike|cut)|(raises?|hikes?|cuts?|lowers?|holds?|keeps?|leaves?)\s+(?:\w+\s+){0,3}rates?\b|"
     r"\bfomc\b|non-?farm|\bnfp\b|payrolls?|\bcpi\b|"
     r"inflation (data|report|rises|falls|jumps|slows|cools)|emergency|intervention|\bdefault(s|ed)?\b|bankrupt\w*|collapse[sd]?|"
     r"flash crash|liquidat\w+|\bhack(ed)?\b|exploit(ed)?|etf (approv\w+|reject\w+|launch\w*)|sec (sues|charges|approv\w+)|"
     r"\bban(s|ned)?\b|sanction\w*|\bwar\b|invasion|missile", 38),
    (r"speech|testimony|minutes|\bpmi\b|\bgdp\b|retail sales|jobless claims|unemployment|earnings|guidance|upgrade|downgrade|"
     r"forecast|outlook|auction|treasury yield|\bopec\b|stimulus|tariff", 20),
    (r"^\W*(breaking|just in|alert|urgent|flash)\b", 15),
))

POSITIVE = frozenset(["surge", "surges", "surged", "rally", "rallies", "rallied", "gain", "gains", "gained", "jump", "jumps", "jumped", "soar", "soars", "soared", "rise", "rises", "rose", "rising", "beat", "beats", "bullish", "approval", "approved", "approves", "inflows", "record", "upgrade", "upgrades", "recovery", "recovers", "rebound", "rebounds", "strengthens", "strong", "boost", "boosts", "optimism", "easing", "adoption", "breakout", "climbs", "climbed", "higher"])
NEGATIVE = frozenset(["plunge", "plunges", "plunged", "crash", "crashes", "crashed", "slump", "slumps", "slid", "fall", "falls", "fell", "falling", "drop", "drops", "dropped", "loss", "losses", "bearish", "ban", "bans", "hack", "hacked", "outflows", "selloff", "sell-off", "downgrade", "downgrades", "recession", "default", "defaults", "fears", "fear", "weakens", "weak", "slides", "tumbles", "tumbled", "lower", "warning", "warns", "crisis", "collapse", "collapses", "liquidations", "liquidation"])
NEGATORS = frozenset(["not", "no", "never", "without", "fails", "fail", "denies", "deny", "despite"])
STOPWORDS = frozenset(["the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "at", "by", "with", "from", "as", "is", "are", "was", "were", "be", "been", "it", "its", "this", "that", "these", "those", "after", "before", "over", "under", "into", "than", "then", "amid", "says", "said", "will", "would", "could", "may", "might", "new", "report", "reports", "update", "live"])
_TOKEN = re.compile(r"[a-z0-9$%.]+")


def _tokens(title: str) -> list[str]:
    return [t.strip(".") for t in _TOKEN.findall(title.lower().replace(",", "")) if t.strip(".")]


def tone(text: str) -> dict[str, Any]:
    """Headline tone in [-1, 1]. A negator within two words flips the word that follows it."""
    toks = _tokens(text)
    pos = neg = 0
    for i, t in enumerate(toks):
        flip = any(w in NEGATORS for w in toks[max(0, i - 2):i])
        if t in POSITIVE:
            pos, neg = (pos, neg + 1) if flip else (pos + 1, neg)
        elif t in NEGATIVE:
            pos, neg = (pos + 1, neg) if flip else (pos, neg + 1)
    score = (pos - neg) / max(1, pos + neg)
    return {"score": round(score, 2), "label": "positive" if score >= 0.25 else "negative" if score <= -0.25 else "neutral"}


def enrich(title: str, summary: str, source: Source) -> dict[str, Any]:
    text = f"{title} {summary}"
    assets = [a for a, rx in ASSET_PATTERNS.items() if rx.search(text)]
    if CRYPTO_RE.search(text) or {"BTCUSDT", "ETHUSDT"} & set(assets):
        category = "crypto"
    elif FOREX_RE.search(text) or {"EURUSD", "GBPUSD", "USDJPY"} & set(assets):
        category = "forex"
    elif COMMODITY_RE.search(text) or {"XAUUSD", "USOIL"} & set(assets):
        category = "commodity"
    elif MACRO_RE.search(text) or "UUP" in assets:
        category = "macro"
    else:
        category = source.focus if source.focus in ("crypto", "forex", "macro") else "markets"
    points = sum(w for rx, w in IMPACT_RULES if rx.search(title) or (w >= 20 and rx.search(summary)))
    score = min(100, round(points + source.trust * 15 + (10 if assets else 0)))
    level = "HIGH" if score >= 55 else "MEDIUM" if score >= 30 else "LOW"
    return {"assets": assets, "category": category, "tags": [t for t, rx in TAGS if rx.search(text)],
            "impact": {"score": score, "level": level}, "tone": tone(title)}


# --------------------------------------------------------------------- engine
def _jaccard(a: frozenset[str], b: frozenset[str]) -> tuple[float, int]:
    inter = len(a & b)
    return (inter / len(a | b) if a and b else 0.0), inter


@dataclass
class _Story:
    id: str
    headline: str
    summary: str
    headline_trust: float
    toks: frozenset[str]
    category: str
    tags: list[str]
    assets: list[str]
    impact: dict[str, Any]
    tone: dict[str, Any]
    published_ms: int
    updated_ms: int
    sources: list[dict[str, Any]] = field(default_factory=list)
    first_seen_ms: int = 0
    image: str = ""


class NewsDesk:
    name = "newsdesk"

    def __init__(self, sources: list[Source], emit: Callable[[str, Any], Awaitable[None]] | None = None,
                 symbols: list[str] | None = None, getter: Callable[[str, dict[str, str]], Awaitable[tuple[int, bytes, dict[str, str]]]] | None = None) -> None:
        self.sources = list(sources)
        self.emit = emit
        self.symbols = symbols or list(ASSET_PATTERNS)
        self._get = getter or self._http_get
        self.stats = FeedStats(self.name, [s.id for s in self.sources], poll_ms=60_000)
        self.stats.enabled = bool(self.sources)
        self._stories: dict[str, _Story] = {}
        self.health: dict[str, dict[str, Any]] = {s.id: {"name": s.name, "ok": None, "lastOk": None, "lastError": None,
                                                           "items": 0, "latencyMs": None} for s in self.sources}
        self._validators: dict[str, dict[str, str]] = {}
        self._last_try: dict[str, float] = {}
        self.updated_ms = 0

    # -- transport --------------------------------------------------------
    async def _http_get(self, url: str, headers: dict[str, str]) -> tuple[int, bytes, dict[str, str]]:
        """GET with a hard size cap. Returns (status, body, response headers)."""
        client = httpx.AsyncClient(timeout=12, follow_redirects=True, headers={"User-Agent": UA, **headers})
        async with client, client.stream("GET", url) as r:
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > MAX_BODY:
                    raise ValueError("response too large")
            return r.status_code, body, {k.lower(): v for k, v in r.headers.items()}

    # -- ingest -----------------------------------------------------------
    def ingest(self, src: Source, items: list[dict[str, Any]], now_ms: int | None = None) -> list[str]:
        """Merge normalised items; returns the ids of stories that are new or gained a source."""
        now_ms = now_ms or int(time.time() * 1000)
        touched: list[str] = []
        for it in items:
            title = (it.get("title") or "").strip()
            if not title or now_ms - it["published_ms"] > STORY_TTL_MS:
                continue
            toks = frozenset(t for t in _tokens(title) if len(t) >= 3 and t not in STOPWORDS)
            ref = {"id": src.id, "name": it.get("outlet") or src.name, "url": it.get("link") or "", "time": it["published_ms"]}
            story = self._match(toks, it["published_ms"])
            if story is None:
                e = enrich(title, it.get("summary") or "", src)
                sid = hashlib.sha1(" ".join(sorted(toks) or [title.lower()]).encode(), usedforsecurity=False).hexdigest()[:12]
                story = _Story(sid, title, it.get("summary") or "", src.trust, toks, e["category"], e["tags"], e["assets"],
                               e["impact"], e["tone"], it["published_ms"], it["published_ms"], [ref], now_ms,
                               _https(it.get("image")))
                self._stories[sid] = story
                touched.append(sid)
                continue
            if any(s["id"] == src.id and s["url"] == ref["url"] for s in story.sources):
                continue
            story.sources.append(ref)
            story.image = story.image or _https(it.get("image"))
            story.published_ms = min(story.published_ms, it["published_ms"])
            story.updated_ms = max(story.updated_ms, it["published_ms"])
            e = enrich(title, it.get("summary") or "", src)
            if e["impact"]["score"] > story.impact["score"]:
                story.impact = e["impact"]
            story.assets = sorted(set(story.assets) | set(e["assets"]))
            story.tags = sorted(set(story.tags) | set(e["tags"]))
            if src.trust > story.headline_trust:         # present the most trusted outlet's wording
                story.headline, story.headline_trust, story.tone = title, src.trust, e["tone"]
                story.summary = it.get("summary") or story.summary
            touched.append(story.id)
        self._prune(now_ms)
        return touched

    def _match(self, toks: frozenset[str], published_ms: int) -> _Story | None:
        best, best_j = None, 0.0
        for s in self._stories.values():
            if abs(s.published_ms - published_ms) > CLUSTER_WINDOW_MS:
                continue
            j, shared = _jaccard(toks, s.toks)
            if shared >= CLUSTER_MIN_SHARED and j >= CLUSTER_JACCARD and j > best_j:
                best, best_j = s, j
        return best

    def _prune(self, now_ms: int) -> None:
        for sid in [k for k, s in self._stories.items() if now_ms - s.published_ms > STORY_TTL_MS]:
            del self._stories[sid]
        if len(self._stories) > MAX_STORIES:
            keep = sorted(self._stories.values(), key=lambda s: self._rank(s, now_ms), reverse=True)[:MAX_STORIES]
            self._stories = {s.id: s for s in keep}

    # -- ranking / views --------------------------------------------------
    @staticmethod
    def _rank(s: _Story, now_ms: int) -> float:
        age_min = max(0.0, (now_ms - s.published_ms) / 60_000)
        return (s.impact["score"] + 12 * min(3, len(s.sources) - 1) + 20 * 0.5 ** (age_min / 90) + (8 if s.assets else 0))

    def _view(self, s: _Story, now_ms: int) -> dict[str, Any]:
        age_min = (now_ms - s.published_ms) / 60_000
        return {"id": s.id, "headline": s.headline, "summary": s.summary, "category": s.category, "tags": s.tags,
                "assets": s.assets, "impact": s.impact, "tone": s.tone, "publishedAt": s.published_ms,
                "updatedAt": s.updated_ms, "ageMin": round(age_min, 1), "nSources": len(s.sources),
                "sources": sorted(s.sources, key=lambda r: r["time"]), "rank": round(self._rank(s, now_ms), 1),
                "breaking": s.impact["level"] == "HIGH" and age_min <= 60, "image": s.image}

    def stories(self, limit: int = 60, category: str | None = None, asset: str | None = None,
                impact: str | None = None, hours: float = 24, q: str | None = None, sort: str = "rank",
                now_ms: int | None = None) -> list[dict[str, Any]]:
        now_ms = now_ms or int(time.time() * 1000)
        rows = []
        for s in self._stories.values():
            if now_ms - s.published_ms > hours * 3600_000:
                continue
            if category and s.category != category:
                continue
            if asset and asset not in s.assets:
                continue
            if impact and s.impact["level"] != impact:
                continue
            if q and q.lower() not in s.headline.lower():
                continue
            rows.append(s)
        key = (lambda s: -s.published_ms) if sort == "latest" else (lambda s: -self._rank(s, now_ms))
        rows.sort(key=key)
        return [self._view(s, now_ms) for s in rows[:max(1, min(200, limit))]]

    def breaking(self, max_age_min: float = 60, now_ms: int | None = None) -> list[dict[str, Any]]:
        now_ms = now_ms or int(time.time() * 1000)
        return [v for v in self.stories(limit=20, impact="HIGH", hours=max_age_min / 60, sort="latest", now_ms=now_ms)]

    def pulse(self, hours: float = 6, now_ms: int | None = None) -> dict[str, Any]:
        """Per-market news volume and headline tone. Tone describes the WORDING of recent headlines
        (impact-weighted), not a price forecast."""
        now_ms = now_ms or int(time.time() * 1000)
        recent = [s for s in self._stories.values() if now_ms - s.published_ms <= hours * 3600_000]

        def agg(rows: list[_Story]) -> dict[str, Any]:
            w = sum(s.impact["score"] for s in rows)
            t = sum(s.tone["score"] * s.impact["score"] for s in rows) / w if w else 0.0
            top = max(rows, key=lambda s: self._rank(s, now_ms), default=None)
            return {"n": len(rows), "high": sum(1 for s in rows if s.impact["level"] == "HIGH"),
                    "tone": round(t, 2), "label": "positive" if t >= 0.2 else "negative" if t <= -0.2 else "neutral",
                    "top": self._view(top, now_ms) if top else None}

        return {"hours": hours, "market": agg(recent),
                "assets": {a: agg([s for s in recent if a in s.assets]) for a in self.symbols},
                "categories": {c: agg([s for s in recent if s.category == c]) for c in ("crypto", "forex", "commodity", "macro", "markets")}}

    def status(self) -> dict[str, Any]:
        live = sum(1 for h in self.health.values() if h["ok"])
        return {"sources": self.health, "live": live, "total": len(self.sources), "stories": len(self._stories),
                "updatedAt": self.updated_ms}

    def legacy_items(self, limit: int = 30, symbol: str | None = None) -> list[dict[str, Any]]:
        """Shape of the old /api/news payload, so existing consumers keep working."""
        out = []
        for v in self.stories(limit=limit, asset=symbol if symbol in self.symbols else None):
            out.append({"headline": v["headline"], "summary": v["summary"], "source": v["sources"][0]["name"],
                        "url": v["sources"][0]["url"], "datetime": v["publishedAt"], "category": v["category"],
                        "symbol": (v["assets"] or [None])[0], "score": v["impact"]["score"]})
        return out

    # -- polling ----------------------------------------------------------
    async def _fetch(self, src: Source) -> list[dict[str, Any]]:
        now_ms = int(time.time() * 1000)
        if src.kind == "yahoo":
            from .news import (
                fetch_news,  # late import: avoids a cycle and keeps this module testable alone
            )
            return [{"title": n["headline"], "link": n.get("url") or "", "summary": "",
                     "published_ms": int(n["datetime"] if n["datetime"] > 1e12 else n["datetime"] * 1000)}
                    for n in await fetch_news(limit=40)]
        headers: dict[str, str] = {}
        v = self._validators.get(src.id, {})
        if v.get("etag"):
            headers["If-None-Match"] = v["etag"]
        if v.get("modified"):
            headers["If-Modified-Since"] = v["modified"]
        status, body, h = await self._get(src.url, headers)
        if status == 304:
            return []
        if status >= 400:
            raise RuntimeError(f"HTTP {status}")
        self._validators[src.id] = {"etag": h.get("etag", ""), "modified": h.get("last-modified", "")}
        if src.kind == "rss":
            items = parse_feed(body, now_ms)
            if "news.google.com" in src.url:
                for it in items:
                    it["title"], it["outlet"] = split_outlet(it["title"])
            return items
        import json
        data = json.loads(body)
        if src.kind == "cryptocompare":
            return [{"title": _clean(d.get("title"), 300), "link": d.get("url") or "", "summary": _clean(d.get("body")), "image": d.get("imageurl") or "",
                     "published_ms": int(d.get("published_on", 0)) * 1000 or now_ms} for d in (data.get("Data") or [])[:MAX_ITEMS_PER_FEED]
                    if isinstance(d, dict)]
        if src.kind == "finnhub":
            return [{"title": _clean(d.get("headline"), 300), "link": d.get("url") or "", "summary": _clean(d.get("summary")), "image": d.get("image") or "",
                     "published_ms": int(d.get("datetime", 0)) * 1000 or now_ms} for d in data[:MAX_ITEMS_PER_FEED] if isinstance(d, dict)]
        raise RuntimeError(f"unknown source kind {src.kind}")

    async def refresh(self, src: Source) -> list[str]:
        t0 = time.time()
        h = self.health[src.id]
        try:
            items = await self._fetch(src)
            touched = self.ingest(src, items)
            h.update(ok=True, lastOk=int(time.time() * 1000), lastError=None, items=len(items),
                     latencyMs=round((time.time() - t0) * 1000))
            self.stats.mark_ok()
            return touched
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            h.update(ok=False, lastError=str(exc)[:160], latencyMs=round((time.time() - t0) * 1000))
            log.warning("news source %s failed: %s", src.id, str(exc).split("?")[0][:160])
            return []

    async def cycle(self, force: bool = False) -> list[str]:
        now = time.time()
        due = [s for s in self.sources if force or now - self._last_try.get(s.id, 0) >= s.interval_s]
        for s in due:
            self._last_try[s.id] = now
        sem = asyncio.Semaphore(5)

        async def one(s: Source) -> list[str]:
            async with sem:
                return await self.refresh(s)

        touched = [i for batch in await asyncio.gather(*(one(s) for s in due)) for i in batch]
        if due:
            self.updated_ms = int(time.time() * 1000)
        if touched and self.emit:
            now_ms = self.updated_ms
            high = [v["id"] for v in self.stories(limit=30, impact="HIGH", hours=2, sort="latest", now_ms=now_ms) if v["id"] in touched]
            await self.emit("news_update", {"updatedAt": now_ms, "new": len(set(touched)), "newHigh": high})
        return touched

    async def run(self) -> None:
        if not self.stats.enabled:
            return
        while True:
            try:
                await self.cycle()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats.mark_error(f"news cycle: {exc}")
            await asyncio.sleep(10)
