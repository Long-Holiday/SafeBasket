import calendar
import html
import re
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import feedparser

from safebasket.contracts.event import CST, MAX_TEXT_CHARS, Article, Source


def publisher_url(link: str) -> str:
    parts = urlsplit(link)
    if parts.hostname == "www.bing.com" and parts.path == "/news/apiclick.aspx":
        return parse_qs(parts.query)["url"][0]
    return link


def parse_rss(xml: bytes) -> list[Article]:
    feed = feedparser.parse(xml)
    if not feed.version or (feed.bozo and not feed.entries):
        raise ValueError("Invalid RSS")
    articles = []
    for entry in feed.entries:
        try:
            published = datetime.fromtimestamp(calendar.timegm(entry["published_parsed"]), UTC)
            media = entry.get("source", {}).get("title") or entry.get("news_source") or "未知媒体"
            source = Source(
                media=media.removesuffix(" on MSN"),
                url=publisher_url(entry["link"]),
                published_at=published.astimezone(CST).date(),
            )
            title = entry["title"].removesuffix(" - " + media)
            snippet = html.unescape(re.sub("<[^>]*>", " ", entry.get("summary", "")))
            articles.append(
                Article(
                    title=title,
                    source=source,
                    timestamp=published,
                    snippet=" ".join(snippet.split())[:MAX_TEXT_CHARS],
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    if feed.entries and not articles:
        raise ValueError("No usable RSS entries")
    return articles
