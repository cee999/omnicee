import asyncio
import time

import feeds.newswire as nw
from feeds.newswire import build_item, merge_items, parse_feed, tag_markets

NOW = 1_800_000_000_000


def _rss(*items):
    body = "".join(f"<item><title>{t}</title><link>{link}</link><pubDate>{d}</pubDate><description>{s}</description></item>" for t, link, d, s in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'


def test_parses_rss_and_atom():
    r = parse_feed(_rss(("Gold jumps as Fed holds", "http://a/1", "Tue, 15 Nov 2022 12:00:00 GMT", "<p>Bullion &amp; more</p>")))
    assert r[0]["title"] == "Gold jumps as Fed holds" and r[0]["summary"] == "Bullion & more" and r[0]["ts"]
    atom = '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>BTC rallies</title><link href="http://b/2"/><updated>2026-12-20T10:00:00Z</updated></entry></feed>'
    a = parse_feed(atom)
    assert a[0]["link"] == "http://b/2" and a[0]["ts"]


def test_garbage_and_hostile_xml_give_nothing():
    assert parse_feed("not xml") == []
    bomb = '<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><rss><channel><item><title>&b;</title><link>x</link></item></channel></rss>'
    assert parse_feed(bomb) == []  # defusedxml refuses entity expansion


def test_items_are_tagged_by_market_impact_and_tone():
    it = build_item({"title": "Gold surges to record high as Fed signals rate cut", "link": "http://x", "summary": "", "ts": NOW - 600_000},
                    "FXStreet", "forex", NOW)
    assert "XAUUSD" in it["markets"] and "UUP" in it["markets"]
    assert it["impact"] == "high" and it["tone"] == "positive" and it["category"] in ("macro", "commodity")


def test_google_news_title_is_split_into_headline_and_publisher():
    it = build_item({"title": "Bitcoin slides below support - Reuters", "link": "http://x", "summary": "", "ts": NOW - 1000},
                    "News: bitcoin", "crypto", NOW)
    assert it["headline"] == "Bitcoin slides below support" and it["source"] == "Reuters" and it["tone"] == "negative"


def test_old_future_and_off_topic_items_are_dropped_or_clamped():
    old = {"title": "Bitcoin rallies", "link": "x", "summary": "", "ts": NOW - 49 * 3_600_000}
    assert build_item(old, "CoinDesk", "crypto", NOW) is None
    future = {"title": "Bitcoin rallies", "link": "x", "summary": "", "ts": NOW + 10 * 3_600_000}
    assert build_item(future, "CoinDesk", "crypto", NOW)["datetime"] == NOW
    off = {"title": "Local bakery wins award", "link": "x", "summary": "", "ts": NOW}
    assert build_item(off, "News: forex", "forex", NOW) is None


def test_same_story_from_two_feeds_shows_once_newest_first():
    a = build_item({"title": "Euro slips as ECB warns", "link": "a", "summary": "", "ts": NOW - 5000}, "FXStreet", "forex", NOW)
    b = build_item({"title": "Euro slips as ECB warns!", "link": "b", "summary": "longer body text here", "ts": NOW - 4000}, "News: forex", "forex", NOW)
    c = build_item({"title": "Oil jumps on OPEC cut", "link": "c", "summary": "", "ts": NOW - 1000}, "News: oil", "commodity", NOW)
    out = merge_items([a, b, c])
    assert [x["headline"][:4] for x in out] == ["Oil ", "Euro"] and out[1]["summary"]


def test_macro_headlines_touch_dollar_and_gold():
    assert set(tag_markets("Powell says inflation still too high")) >= {"UUP", "XAUUSD"}


def test_one_dead_source_does_not_hide_the_rest(monkeypatch):
    nw.reset_wire_cache()
    now = int(time.time() * 1000)
    feed = _rss(("Bitcoin rallies past resistance", "http://z", time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(now / 1000)), ""))

    async def fake_get(client, url):
        if "coindesk" in url:
            return feed
        raise RuntimeError("HTTP 403")
    monkeypatch.setattr(nw, "_get", fake_get)
    out = asyncio.run(nw.fetch_wire())
    assert len(out["items"]) == 1 and out["liveSources"] == 1
    assert out["sources"]["FXStreet"]["ok"] is False and out["sources"]["CoinDesk"]["ok"] is True
    nw.reset_wire_cache()
