from feeds.newsdesk import DEFAULT_SOURCES, NewsDesk, parse_feed

FEED = b"""<rss xmlns:media="http://search.yahoo.com/mrss/"><channel>
<item><title>Bitcoin rallies hard today</title><media:content url="https://cdn.x.com/a.jpg" medium="image"/></item>
<item><title>Gold slips as dollar firms</title><enclosure url="https://cdn.x.com/b.png" type="image/png"/></item>
<item><title>Euro steady before ECB</title><description>&lt;img src="https://cdn.x.com/c.webp"&gt; text</description></item>
<item><title>Yen weakens again overnight</title><media:content url="http://cdn.x.com/insecure.jpg" medium="image"/></item>
</channel></rss>"""


def test_images_are_taken_from_feeds_and_only_over_https():
    assert [i["image"] for i in parse_feed(FEED)] == [
        "https://cdn.x.com/a.jpg", "https://cdn.x.com/b.png", "https://cdn.x.com/c.webp", ""]


def test_story_view_carries_the_image():
    desk = NewsDesk(list(DEFAULT_SOURCES))
    desk.ingest(DEFAULT_SOURCES[0], parse_feed(FEED))
    assert "https://cdn.x.com/a.jpg" in {s["image"] for s in desk.stories()}
