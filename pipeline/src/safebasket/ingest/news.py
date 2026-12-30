import base64
import calendar
import html
import ipaddress
import logging
import re
import socket
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import feedparser
import httpx
from googlenewsdecoder import GoogleDecoder

from safebasket.contracts.event import CST, Article, Source, clean_url

from .throttle import GoogleThrottle

RSS = "https://news.google.com/rss/search"
logger = logging.getLogger(__name__)


def parse_rss(xml: bytes) -> list[Article]:
    feed = feedparser.parse(xml)
    if not feed.version or (feed.bozo and not feed.entries):
        raise ValueError("Invalid RSS")
    articles = []
    for entry in feed.entries:
        try:
            published = datetime.fromtimestamp(calendar.timegm(entry["published_parsed"]), UTC)
            media = entry.get("source", {}).get("title") or "未知媒体"
            source = Source(
                media=media, url=entry["link"], published_at=published.astimezone(CST).date()
            )
            title = entry["title"].removesuffix(" - " + media)
            snippet = html.unescape(re.sub("<[^>]*>", " ", entry.get("summary", "")))
            articles.append(
                Article(
                    title=title,
                    source=source,
                    timestamp=published,
                    snippet=" ".join(snippet.split())[:1800],
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    if feed.entries and not articles:
        raise ValueError("No usable RSS entries")
    return articles


def search(client: httpx.Client, query: str, hours: int) -> bytes:
    response = client.get(
        RSS,
        params={
            "q": f"{query} when:{hours // 24}d",
            "hl": "zh-CN",
            "gl": "CN",
            "ceid": "CN:zh-Hans",
        },
    )
    response.raise_for_status()
    return response.content


def collect(
    client: httpx.Client,
    throttle: GoogleThrottle,
    queries: dict[str, str],
    hours: int,
    *,
    raw_dir: Path | None = None,
) -> tuple[list[Article], int]:
    articles = []
    failures = 0
    for index, (name, query) in enumerate(queries.items()):
        try:
            content = throttle.run(partial(search, client, query, hours))
            articles.extend(parse_rss(content))
            if raw_dir is not None:
                (raw_dir / f"{index:02d}.xml").write_bytes(content)
        except (ValueError, httpx.HTTPError) as exc:
            logger.warning("RSS %s failed: %s", name, type(exc).__name__)
            failures += 1
    return articles, failures


def public_url(url: str) -> str:
    url = clean_url(url)
    parts = urlsplit(url)
    if not parts.hostname or parts.port not in (None, 80, 443):
        raise ValueError("Invalid news host")
    for addr in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(addr[4][0])
        if not ip.is_global or ip.is_multicast:
            raise ValueError("Non-public news host")
    return url


def download(client: httpx.Client, url: str) -> tuple[str, str]:
    for _ in range(4):
        url = public_url(url)
        with client.stream("GET", url, follow_redirects=False) as response:
            if response.is_redirect and "location" in response.headers:
                url = urljoin(url, response.headers["location"])
                continue
            response.raise_for_status()
            if "html" not in response.headers.get("content-type", ""):
                return url, ""
            payload = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                payload.extend(chunk)
                if len(payload) > 2_000_000:
                    return url, ""
            if re.search(rb"captcha|verify you are human", payload, re.I):
                return url, ""
            from trafilatura import extract

            text = extract(bytes(payload), include_comments=False, favor_precision=True) or ""
            return url, text[:1800]
    return url, ""


def legacy(url: str) -> str | None:
    token = urlsplit(url).path.split("/")[-1]
    try:
        match = re.search(rb"https?://[\x21-\x7e]+", base64.urlsafe_b64decode(token + "==="))
        if match:
            return clean_url(match[0].decode("ascii"))
    except ValueError:
        pass
    return None


class Reader:
    def __init__(self, client: httpx.Client, decoder: GoogleDecoder, throttle: GoogleThrottle):
        self.client = client
        self.decoder = decoder
        self.throttle = throttle
        self.failures = 0

    def decode(self, url: str) -> str:
        result = self.decoder.decode_google_news_url(url)
        if not result.get("decoded_url"):
            raise ValueError(result.get("message"))
        return clean_url(result["decoded_url"])

    def enrich(self, article: Article) -> Article:
        url = article.source.url
        try:
            if urlsplit(url).hostname == "news.google.com":
                decoded = legacy(url)
                if not decoded:
                    if self.failures >= 5:
                        return article
                    self.failures += 1
                    decoded = self.throttle.run(partial(self.decode, url))
                    self.failures = 0
                url = decoded
            url, text = download(self.client, url)
            source = Source(
                media=article.source.media, url=url, published_at=article.source.published_at
            )
            return article.model_copy(
                update={"source": source, "body": text if len(text) >= 30 else ""}
            )
        except (OSError, httpx.HTTPError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            logger.info("Using RSS fallback: %s", type(exc).__name__)
            return article
