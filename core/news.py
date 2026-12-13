"""Small async RSS reader for contextual crypto headlines in the local dashboard."""
from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import aiohttp
from loguru import logger


@dataclass(frozen=True)
class NewsItem:
    """One sanitized headline linked to its publisher's original story."""

    source: str
    title: str
    link: str
    published_at: str | None

    def as_dict(self) -> dict[str, str | None]:
        """Return JSON-ready fields without article bodies or embedded markup."""
        return {
            "source": self.source,
            "title": self.title,
            "link": self.link,
            "published_at": self.published_at,
        }


class NewsFeed:
    """Fetch and deduplicate a bounded set of headlines from configurable RSS/Atom feeds."""

    def __init__(self, urls: list[str], *, refresh_sec: int = 300, max_items: int = 40) -> None:
        if refresh_sec < 1 or max_items < 1:
            raise ValueError("news refresh and item limits must be positive")
        self.urls = tuple(urls)
        self.refresh_sec = refresh_sec
        self.max_items = max_items
        self.items: tuple[NewsItem, ...] = ()
        self.updated_at: str | None = None

    async def run(self, stop: asyncio.Event) -> None:
        """Poll feeds without blocking trading tasks and retain the latest good cache on errors."""
        timeout = aiohttp.ClientTimeout(total=8)
        headers = {"User-Agent": "ScalperLocalDashboard/1.0 (RSS headline reader)"}
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            while not stop.is_set():
                await self.refresh(session)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self.refresh_sec)
                except asyncio.TimeoutError:
                    continue

    async def refresh(self, session: aiohttp.ClientSession) -> tuple[NewsItem, ...]:
        """Fetch all configured sources concurrently; one bad source does not hide the others."""
        results = await asyncio.gather(*(self._fetch_one(session, url) for url in self.urls), return_exceptions=True)
        merged: dict[str, NewsItem] = {}
        for url, result in zip(self.urls, results, strict=True):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, BaseException):
                host = urlparse(url).hostname or "configured feed"
                logger.warning("News feed {} unavailable ({})", host, type(result).__name__)
                continue
            for item in result:
                merged[item.link] = item
        self.items = tuple(sorted(merged.values(), key=lambda item: item.published_at or "", reverse=True)[: self.max_items])
        self.updated_at = datetime.now(timezone.utc).isoformat()
        return self.items

    async def _fetch_one(self, session: aiohttp.ClientSession, url: str) -> list[NewsItem]:
        """Read one bounded XML document and parse only headline metadata."""
        parsed_url = urlparse(url)
        if parsed_url.scheme != "https" or not parsed_url.hostname:
            raise ValueError("news feeds must use HTTPS")
        async with session.get(url, allow_redirects=True, max_redirects=3) as response:
            response.raise_for_status()
            body = await response.content.read(1_000_001)
        if len(body) > 1_000_000:
            raise ValueError("news feed exceeds 1 MB")
        return self.parse_xml(body, parsed_url.hostname)

    @classmethod
    def parse_xml(cls, body: bytes, source: str) -> list[NewsItem]:
        """Parse RSS 2.0 or Atom entries while allowing only HTTPS story links."""
        root = ET.fromstring(body)
        items: list[NewsItem] = []
        for node in root.iter():
            if cls._local_name(node.tag) not in {"item", "entry"}:
                continue
            fields = {cls._local_name(child.tag): child for child in list(node)}
            title = cls._text(fields.get("title"))[:300]
            link_node = fields.get("link")
            link = ""
            if link_node is not None:
                link = (link_node.attrib.get("href") or cls._text(link_node)).strip()
            link_parts = urlparse(link)
            if not title or link_parts.scheme != "https" or not link_parts.hostname:
                continue
            date_node = next((fields[name] for name in ("pubdate", "published", "updated") if name in fields), None)
            published = cls._text(date_node)
            items.append(NewsItem(source=source, title=title, link=link, published_at=cls._parse_date(published)))
        return items

    @staticmethod
    def _local_name(tag: str) -> str:
        """Remove an XML namespace before matching a standard RSS/Atom field name."""
        return tag.rsplit("}", 1)[-1].lower()

    @staticmethod
    def _text(node: ET.Element | None) -> str:
        """Join textual XML content and trim whitespace without rendering HTML."""
        return " ".join("".join(node.itertext()).split()) if node is not None else ""

    @staticmethod
    def _parse_date(value: str) -> str | None:
        """Normalize RSS email dates or Atom ISO dates to a UTC ISO string."""
        if not value:
            return None
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
