"""Bounded RSS/Atom parsing without network access or unsafe story links."""
from core.news import NewsFeed


def test_rss_parser_normalizes_dates_and_drops_non_https_links() -> None:
    body = b"""<?xml version='1.0'?>
    <rss version='2.0'><channel>
      <item><title>Bitcoin market update</title><link>https://news.example/story-1</link>
        <pubDate>Sun, 13 Dec 2026 08:00:00 +0000</pubDate></item>
      <item><title>Unsafe link</title><link>http://news.example/story-2</link></item>
    </channel></rss>"""

    items = NewsFeed.parse_xml(body, "news.example")

    assert len(items) == 1
    assert items[0].title == "Bitcoin market update"
    assert items[0].link == "https://news.example/story-1"
    assert items[0].published_at == "2026-12-13T08:00:00+00:00"


def test_atom_parser_reads_namespaced_entries_and_html_text_safely() -> None:
    body = b"""<?xml version='1.0'?>
    <feed xmlns='http://www.w3.org/2005/Atom'>
      <entry><title>Exchange &amp; market update</title>
        <link href='https://news.example/story' rel='alternate'/>
        <updated>2026-12-13T08:30:00Z</updated></entry>
    </feed>"""

    items = NewsFeed.parse_xml(body, "news.example")

    assert len(items) == 1
    assert items[0].title == "Exchange & market update"
    assert items[0].link == "https://news.example/story"
    assert items[0].published_at == "2026-12-13T08:30:00+00:00"
