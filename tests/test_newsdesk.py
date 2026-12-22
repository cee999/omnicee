"""News desk: hostile-input-safe parsing, enrichment, story clustering, ranking, source isolation."""

from __future__ import annotations

import asyncio
import json

import pytest

from feeds.newsdesk import (
    DEFAULT_SOURCES,
    NewsDesk,
    Source,
    enrich,
    extra_sources,
    finnhub_sources,
    parse_feed,
    split_outlet,
    tone,
    wire_sources,
)

NOW = 1_800_000_000_000
MIN = 60_000
FED = Source("fed", "Federal Reserve", "rss", "https://fed.example/rss", "macro", 1.0)
CNBC = Source("cnbc", "CNBC", "rss", "https://cnbc.example/rss", "markets", 0.8)
CDESK = Source("coindesk", "CoinDesk", "rss", "https://coindesk.example/rss", "crypto", 0.8)
YAH = Source("fxs", "FXStreet", "rss", "https://fxs.example/rss", "forex", 0.7)

RSS = b"""<?xml version="1.0"?><rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
<item><title>Fed raises rates by 25 basis points</title><link>https://x.example/1</link>
 <description><![CDATA[<p>The Fed &amp; Powell said <b>inflation</b> remains high.</p>]]></description>
 <pubDate>Fri, 18 Dec 2026 15:00:00 GMT</pubDate></item>
<item><title></title><link>https://x.example/empty</link></item>
<item><title>Gold edges higher</title><link>https://x.example/2</link><dc:date>2026-12-18T14:00:00Z</dc:date></item>
</channel></rss>"""
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Bitcoin steadies</title>
<link rel="alternate" href="https://a.example/btc"/><summary>&lt;i&gt;Calm&lt;/i&gt; trade</summary>
<updated>2026-12-18T10:00:00+00:00</updated></entry></feed>"""


def test_parse_rss_and_atom_clean_html_and_dates():
    rows = parse_feed(RSS, NOW)
    assert [r["title"] for r in rows] == ["Fed raises rates by 25 basis points", "Gold edges higher"]   # empty title skipped
    assert rows[0]["summary"] == "The Fed & Powell said inflation remains high."
    assert rows[0]["published_ms"] == 1_797_606_000_000 and rows[0]["link"] == "https://x.example/1"
    assert rows[1]["published_ms"] == 1_797_602_400_000                                                 # dc:date ISO
    atom = parse_feed(ATOM, NOW)[0]
    assert atom["link"] == "https://a.example/btc" and atom["summary"] == "Calm trade"


def test_parse_refuses_xml_bombs_entities_and_oversize():
    bomb = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]><rss><channel><item><title>&lol2;</title></item></channel></rss>'
    with pytest.raises(ValueError, match="DTD"):
        parse_feed(bomb)
    with pytest.raises(ValueError, match="too large"):
        parse_feed(b"<rss>" + b"x" * 2_100_000)
    with pytest.raises(Exception):  # noqa: B017 - malformed XML must raise, never hang or return junk
        parse_feed(b"<rss><item><title>broken")


def test_future_dated_items_are_clamped_to_now():
    feed = b"<rss><channel><item><title>Time traveller headline</title><pubDate>Mon, 01 Jan 2035 00:00:00 GMT</pubDate></item></channel></rss>"
    assert parse_feed(feed, NOW)[0]["published_ms"] == NOW


@pytest.mark.parametrize(("title", "src", "assets", "category", "level"), [
    ("Fed raises rates by 25 basis points", FED, ["UUP"], "macro", "HIGH"),
    ("Spot Bitcoin ETF approval sparks rally", CDESK, ["BTCUSDT"], "crypto", "HIGH"),
    ("Gold edges higher ahead of speech", CNBC, ["XAUUSD"], "commodity", "MEDIUM"),
    ("Local bakery wins award", CNBC, [], "markets", "LOW"),
])
def test_enrich_assets_category_and_impact(title, src, assets, category, level):
    e = enrich(title, "", src)
    assert e["assets"] == assets and e["category"] == category and e["impact"]["level"] == level
    assert 0 <= e["impact"]["score"] <= 100


def test_enrich_tags_and_breaking_prefix():
    e = enrich("BREAKING: exchange hacked, SEC sues operator", "", CDESK)
    assert {"security", "regulation"} <= set(e["tags"]) and e["impact"]["level"] == "HIGH"


def test_tone_is_negation_aware_and_bounded():
    assert tone("Bitcoin surges to record high")["label"] == "positive"
    assert tone("Bitcoin plunges as exchange is hacked")["label"] == "negative"
    assert tone("Bitcoin does not surge after ETF decision")["label"] == "negative"      # negator flips
    assert tone("Gold plunges as dollar strengthens")["label"] == "neutral"              # cancels out
    assert tone("")["score"] == 0.0 and -1 <= tone("fall fall fall drop")["score"] <= 1


def _desk(**kw):
    return NewsDesk([FED, CNBC, CDESK, YAH], **kw)


def _item(title, t=NOW - 5 * MIN, link="https://x.example/a", summary=""):
    return {"title": title, "link": link, "summary": summary, "published_ms": t}


def test_same_event_from_two_outlets_becomes_one_confirmed_story():
    d = _desk()
    d.ingest(CNBC, [_item("Fed raises interest rates by 25 basis points", link="https://cnbc.example/1")], NOW)
    touched = d.ingest(FED, [_item("Federal Reserve raises interest rates by 25 basis points, Powell says", t=NOW - 4 * MIN,
                                   link="https://fed.example/1")], NOW)
    rows = d.stories(now_ms=NOW)
    assert len(rows) == 1 and rows[0]["nSources"] == 2 and touched == [rows[0]["id"]]
    assert rows[0]["headline"].startswith("Federal Reserve")          # the more trusted outlet's wording wins
    assert {s["name"] for s in rows[0]["sources"]} == {"CNBC", "Federal Reserve"}
    # a different event is NOT merged, and re-ingesting the same article is idempotent
    d.ingest(CDESK, [_item("Bitcoin falls below $60,000 as traders liquidate", link="https://cd.example/1")], NOW)
    d.ingest(FED, [_item("Federal Reserve raises interest rates by 25 basis points, Powell says", link="https://fed.example/1")], NOW)
    assert len(d.stories(now_ms=NOW)) == 2 and d.stories(q="federal", now_ms=NOW)[0]["nSources"] == 2


def test_ranking_prefers_high_impact_confirmed_and_fresh_stories():
    d = _desk()
    d.ingest(CNBC, [_item("Local retailer opens new store downtown", t=NOW - MIN, link="u1")], NOW)
    d.ingest(CNBC, [_item("Fed raises interest rates by 25 basis points", t=NOW - 50 * MIN, link="u2")], NOW)
    d.ingest(FED, [_item("Federal Reserve raises interest rates by 25 basis points, Powell says", t=NOW - 48 * MIN, link="u3")], NOW)
    ranked = d.stories(now_ms=NOW)
    assert ranked[0]["headline"].startswith("Federal Reserve")
    assert ranked[0]["breaking"] is True and ranked[0]["impact"]["level"] == "HIGH"
    latest = d.stories(sort="latest", now_ms=NOW)
    assert latest[0]["headline"].startswith("Local retailer")            # newest first when asked
    assert [b["id"] for b in d.breaking(now_ms=NOW)] == [ranked[0]["id"]]


def test_filters_and_ttl_prune():
    d = _desk()
    d.ingest(CDESK, [_item("Bitcoin rallies on ETF inflows", link="a")], NOW)
    d.ingest(YAH, [_item("Euro slips as ECB signals caution", link="b")], NOW)
    d.ingest(CNBC, [_item("Ancient headline about gold", t=NOW - 40 * 3600_000, link="c")], NOW)   # older than TTL: dropped
    assert len(d.stories(now_ms=NOW)) == 2
    assert [s["category"] for s in d.stories(category="crypto", now_ms=NOW)] == ["crypto"]
    assert d.stories(asset="EURUSD", now_ms=NOW)[0]["headline"].startswith("Euro")
    assert d.stories(impact="HIGH", now_ms=NOW) == [] or all(s["impact"]["level"] == "HIGH" for s in d.stories(impact="HIGH", now_ms=NOW))
    later = NOW + 37 * 3600_000
    d.ingest(CNBC, [_item("Another note", t=later - MIN, link="z")], later)                      # time passes: old stories expire
    assert [r["headline"] for r in d.stories(hours=100, now_ms=later)] == ["Another note"]


def test_pulse_counts_and_impact_weighted_tone():
    d = _desk()
    d.ingest(CDESK, [_item("Bitcoin surges to record high on ETF approval", link="a"),
                     _item("Bitcoin slips slightly in quiet trade", link="b", t=NOW - 10 * MIN)], NOW)
    d.ingest(CNBC, [_item("Oil plunges as OPEC fears grow", link="c")], NOW)
    p = d.pulse(now_ms=NOW)
    btc, oil = p["assets"]["BTCUSDT"], p["assets"]["USOIL"]
    assert btc["n"] == 2 and btc["label"] in {"positive", "neutral"} and btc["top"]["headline"].startswith("Bitcoin surges")
    assert oil["n"] == 1 and oil["label"] == "negative" and p["assets"]["EURUSD"]["n"] == 0
    assert p["market"]["n"] == 3 and set(p["categories"]) == {"crypto", "forex", "commodity", "macro", "markets"}


def test_legacy_items_keep_the_old_shape():
    d = _desk()
    d.ingest(CDESK, [_item("Bitcoin rallies on ETF inflows", link="https://cd.example/1")], NOW)
    row = d.legacy_items(limit=5)[0]
    assert {"headline", "summary", "source", "url", "datetime", "category", "symbol", "score"} <= set(row)
    assert row["source"] == "CoinDesk" and row["symbol"] == "BTCUSDT"


# ------------------------------------------------------------------ polling
def _getter(table):
    calls = []

    async def get(url, headers):
        calls.append((url, dict(headers)))
        v = table[url]
        if isinstance(v, Exception):
            raise v
        return v
    get.calls = calls
    return get


def test_one_failing_source_does_not_affect_the_others_and_is_reported():
    g = _getter({FED.url: (200, RSS, {"etag": "abc"}), CNBC.url: RuntimeError("HTTP 403"),
                 CDESK.url: (200, b"<rss><channel></channel></rss>", {}), YAH.url: (200, b"not xml at all", {})})
    d = NewsDesk([FED, CNBC, CDESK, YAH], getter=g)
    asyncio.run(d.cycle(force=True))
    st = d.status()
    assert st["live"] == 2 and st["total"] == 4 and d.health["cnbc"]["ok"] is False
    assert "403" in d.health["cnbc"]["lastError"] and d.health["fxs"]["ok"] is False
    assert d.health["fed"]["ok"] is True and d.health["fed"]["items"] == 2 and len(d.stories(now_ms=NOW + 10**9)) >= 0


def test_conditional_get_uses_etag_and_treats_304_as_healthy():
    g = _getter({FED.url: (200, RSS, {"etag": "v1", "last-modified": "Fri, 18 Dec 2026 15:00:00 GMT"})})
    d = NewsDesk([FED], getter=g)
    asyncio.run(d.cycle(force=True))
    table = {FED.url: (304, b"", {})}

    async def second(url, headers):
        assert headers.get("If-None-Match") == "v1" and "If-Modified-Since" in headers
        return table[url]
    d._get = second
    asyncio.run(d.cycle(force=True))
    assert d.health["fed"]["ok"] is True and d.health["fed"]["items"] == 0


def test_cycle_honours_intervals_and_emits_breaking_events(monkeypatch):
    import feeds.newsdesk as nd
    fresh_rss = b"<rss><channel><item><title>Fed raises rates by 25 basis points</title><link>https://f/1</link></item></channel></rss>"
    monkeypatch.setattr(nd.time, "time", lambda: NOW / 1000)
    g = _getter({FED.url: (200, fresh_rss, {})})
    events = []

    async def emit(ch, payload):
        events.append((ch, payload))

    d = NewsDesk([FED], emit=emit, getter=g)
    asyncio.run(d.cycle())
    asyncio.run(d.cycle())                                                   # not due yet: no second request
    assert len(g.calls) == 1
    assert events and events[0][0] == "news_update" and events[0][1]["new"] == 1 and events[0][1]["newHigh"]


def test_json_sources_cryptocompare_and_finnhub_parse():
    cc = Source("cc", "CryptoCompare", "cryptocompare", "https://cc.example", "crypto", 0.6)
    fh = Source("fh", "Finnhub Forex", "finnhub", "https://fh.example", "forex", 0.8)
    g = _getter({cc.url: (200, json.dumps({"Data": [{"title": "Ethereum upgrade goes live", "url": "https://cc/1",
                                                      "body": "<p>Staking withdrawals</p>", "published_on": NOW // 1000 - 60}]}).encode(), {}),
                 fh.url: (200, json.dumps([{"headline": "Dollar slips after Fed minutes", "url": "https://fh/1",
                                            "summary": "USD weaker", "datetime": NOW // 1000 - 120}]).encode(), {})})
    d = NewsDesk([cc, fh], getter=g)
    import feeds.newsdesk as nd
    nd_time = nd.time.time
    nd.time.time = lambda: NOW / 1000
    try:
        asyncio.run(d.cycle(force=True))
    finally:
        nd.time.time = nd_time
    heads = {s["headline"] for s in d.stories(now_ms=NOW)}
    assert heads == {"Ethereum upgrade goes live", "Dollar slips after Fed minutes"}


def test_source_builders():
    assert finnhub_sources("") == [] and len(finnhub_sources("K")) == 3
    ex = extra_sources("https://www.example.com/feed.xml, ftp://bad.example/x, https://b.example/rss")
    assert [e.name for e in ex] == ["example.com", "b.example"]


@pytest.mark.parametrize("title", [
    "Fed raises interest rates by 25 basis points", "ECB cuts key interest rate for third time",
    "Bank of England holds rates steady", "BoJ hikes rates for first time in years",
])
def test_rate_decisions_are_high_impact_however_they_are_worded(title):
    assert enrich(title, "", CNBC)["impact"]["level"] == "HIGH"


def test_wire_sources_reuse_the_shared_list_without_duplicates():
    from feeds.newswire import SOURCES
    extra = wire_sources(DEFAULT_SOURCES)
    urls = [s.url for s in [*DEFAULT_SOURCES, *extra]]
    assert len(urls) == len(set(urls)), "a feed must never be polled twice"
    assert any("news.google.com" in s.url for s in extra) and all(s.trust <= 0.6 for s in extra)
    assert len(extra) == len([1 for _, u, _ in SOURCES if u not in {d.url for d in DEFAULT_SOURCES}])
    assert wire_sources([Source("x", "x", "rss", u) for _, u, _ in SOURCES]) == []


def test_google_news_outlet_suffix_is_split_so_stories_still_cluster():
    assert split_outlet("Bitcoin falls below $60,000 as traders liquidate - Reuters") == ("Bitcoin falls below $60,000 as traders liquidate", "Reuters")
    assert split_outlet("Plain headline without outlet")[1] is None
    d = NewsDesk([CDESK])
    gn = Source("gn1", "News: bitcoin", "rss", "https://news.google.com/rss/search?q=bitcoin", "crypto", 0.5)
    t1, o1 = split_outlet("Bitcoin falls below $60,000 as traders liquidate - Reuters")
    d.ingest(gn, [{**_item(t1, link="https://gn/1"), "outlet": o1}], NOW)
    d.ingest(CDESK, [_item("Bitcoin falls below $60,000 as traders liquidate", link="https://cd/1")], NOW)
    rows = d.stories(now_ms=NOW)
    assert len(rows) == 1 and {s["name"] for s in rows[0]["sources"]} == {"Reuters", "CoinDesk"}
