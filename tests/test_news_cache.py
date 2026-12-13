"""News fetch: cached, single-flight, stale-on-failure, bounded, URL-safe.

Before this, every /api/news call (and every engine cycle) fired 22 uncached
Yahoo requests. Under dashboard load that is an upstream ban and a CPU sink.
"""

from __future__ import annotations

import asyncio
import time

import pytest

import feeds.news as news


@pytest.fixture(autouse=True)
def _clean():
    news.reset_news_cache()
    yield
    news.reset_news_cache()


def _payload(title: str = "Federal Reserve holds interest rates; gold and dollar move"):
    return {"news": [{"title": title, "publisher": "T", "link": "http://x/1",
                      "providerPublishTime": int(time.time()), "relatedTickers": ["GC=F"]}]}


def _count_calls(monkeypatch, fn):
    calls: list[str] = []

    async def fake(url, **kw):
        calls.append(url)
        return await fn(url)

    monkeypatch.setattr(news, "fetch_json", fake)
    return calls


def test_repeat_calls_hit_the_cache_not_yahoo(monkeypatch):
    async def ok(_url):
        return _payload()

    calls = _count_calls(monkeypatch, ok)

    async def go():
        first = await news.fetch_news(limit=30)
        n_after_first = len(calls)
        for _ in range(50):
            assert await news.fetch_news(limit=30) == first
        return first, n_after_first

    first, n = asyncio.run(go())
    assert first, "scoring should keep the relevant headline"
    assert n == len(news.TOPIC_QUERIES)       # one fan-out ...
    assert len(calls) == n                    # ... and 50 more calls cost nothing


def test_concurrent_callers_share_one_upstream_fetch(monkeypatch):
    async def slow(_url):
        await asyncio.sleep(0.05)
        return _payload()

    calls = _count_calls(monkeypatch, slow)

    async def go():
        return await asyncio.gather(*(news.fetch_news(limit=5) for _ in range(200)))

    results = asyncio.run(go())
    assert all(r == results[0] for r in results)
    assert len(calls) == len(news.TOPIC_QUERIES)   # not 200 x 22


def test_limit_is_applied_per_caller_not_baked_into_the_cache(monkeypatch):
    async def many(_url):
        return {"news": [{"title": f"Federal Reserve inflation rates story {i} gold dollar",
                          "providerPublishTime": int(time.time()) - i} for i in range(6)]}

    _count_calls(monkeypatch, many)

    async def go():
        return len(await news.fetch_news(limit=2)), len(await news.fetch_news(limit=30))

    small, large = asyncio.run(go())
    assert small == 2 and large > 2


def test_last_good_result_is_served_when_upstream_goes_dark(monkeypatch):
    state = {"up": True}

    async def flaky(_url):
        if state["up"]:
            return _payload()
        raise RuntimeError("HTTP 429")

    _count_calls(monkeypatch, flaky)

    async def go():
        good = await news.fetch_news()
        state["up"] = False
        # expire the fresh entry so a refresh is attempted
        for k, (_exp, items) in list(news._cache.items()):
            news._cache[k] = (0.0, items)
        stale = await news.fetch_news()
        return good, stale

    good, stale = asyncio.run(go())
    assert good and stale == good            # the panel does not go blank


def test_total_outage_returns_empty_and_does_not_hammer(monkeypatch):
    async def down(_url):
        raise RuntimeError("network down")

    calls = _count_calls(monkeypatch, down)

    async def go():
        a = await news.fetch_news()
        b = await news.fetch_news()
        return a, b

    a, b = asyncio.run(go())
    assert a == [] and b == []
    assert len(calls) == len(news.TOPIC_QUERIES)  # the empty answer is cached briefly


def test_cache_is_bounded_against_unique_symbol_spam(monkeypatch):
    async def ok(_url):
        return _payload()

    _count_calls(monkeypatch, ok)

    async def go():
        for i in range(news.NEWS_CACHE_MAX_KEYS * 3):
            await news.fetch_news(symbol=f"SYM{i}")

    asyncio.run(go())
    assert len(news._cache) <= news.NEWS_CACHE_MAX_KEYS
    assert len(news._last_good) <= news.NEWS_CACHE_MAX_KEYS


def test_symbol_is_url_encoded_and_length_capped(monkeypatch):
    async def ok(_url):
        return _payload()

    calls = _count_calls(monkeypatch, ok)
    asyncio.run(news.fetch_news(symbol="gold&newsCount=999#x " + "A" * 200))
    url = calls[0]
    assert "&newsCount=999" not in url           # cannot inject query parameters
    assert "%26" in url and "%23" in url
    assert url.count("newsCount=") == 1
    assert len(url) < 250                        # the 200-char tail was cut


def test_a_cancelled_caller_does_not_kill_the_shared_fetch(monkeypatch):
    async def slow(_url):
        await asyncio.sleep(0.05)
        return _payload()

    calls = _count_calls(monkeypatch, slow)

    async def go():
        impatient = asyncio.create_task(news.fetch_news())
        patient = asyncio.create_task(news.fetch_news())
        await asyncio.sleep(0.01)
        impatient.cancel()
        return await patient

    assert asyncio.run(go())
    assert len(calls) == len(news.TOPIC_QUERIES)
