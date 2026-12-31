import ipaddress
import logging
import re
import socket
from collections.abc import Callable, Mapping
from functools import partial
from itertools import product
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from safebasket.contracts.event import MAX_TEXT_CHARS, Article, Source, clean_url

from . import msn
from .bing import Bing
from .feed import parse_rss
from .google import HOST, Google, legacy

FETCH_ERRORS = (OSError, httpx.HTTPError, ValueError, TypeError, KeyError, RuntimeError)
logger = logging.getLogger(__name__)
type PageSink = Callable[[str, bytes], None]
type PageFetch = Callable[[str], str]


def collect(
    google: Google,
    bing: Bing,
    queries: Mapping[str, str],
    backup: Mapping[str, str],
    spans: list[str],
    hours: int,
    *,
    raw_dir: Path | None = None,
) -> tuple[list[Article], int]:
    articles = []
    failures = 0
    for index, (name, span) in enumerate(product(queries, spans)):
        fallback_xml: bytes | None = None
        for search, suffix in (
            (partial(google.search, queries[name], span), "xml"),
            (partial(bing.search, backup[name], hours), "bing.xml"),
        ):
            try:
                content = search()
                parsed = parse_rss(content)
            except (ValueError, httpx.HTTPError) as exc:
                logger.warning("RSS %s (%s) failed: %s", name, suffix, type(exc).__name__)
                failures += suffix == "xml"
                continue
            if not parsed and suffix == "xml":
                fallback_xml = content
                continue
            if not parsed and fallback_xml is not None:
                continue
            articles.extend(parsed)
            if raw_dir is not None:
                (raw_dir / f"{index:02d}.{suffix}").write_bytes(content)
            fallback_xml = None
            break
        if fallback_xml is not None and raw_dir is not None:
            (raw_dir / f"{index:02d}.xml").write_bytes(fallback_xml)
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


def readable(page: bytes) -> str:
    from trafilatura import extract

    return extract(page, include_comments=False, favor_precision=True) or ""


def download_msn(client: httpx.Client, source: str, keep: PageSink | None) -> str:
    response = client.get(source)
    response.raise_for_status()
    if keep:
        keep(source, response.content)
    return readable(msn.document(response.content))


def download(client: httpx.Client, url: str, keep: PageSink | None = None) -> tuple[str, str]:
    if source := msn.content_url(url):
        return url, download_msn(client, source, keep)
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
            if keep:
                keep(url, bytes(payload))
            return url, readable(bytes(payload))
    return url, ""


def sourced(article: Article, media: str, url: str, text: str) -> Article:
    source = Source(media=media, url=url, published_at=article.source.published_at)
    body = text[:MAX_TEXT_CHARS] if len(text) >= 30 else ""
    return article.model_copy(update={"source": source, "body": body})


class Reader:
    def __init__(
        self,
        client: httpx.Client,
        google: Google,
        bing: Bing,
        fallback: PageFetch,
        keep: PageSink | None = None,
    ):
        self.client = client
        self.fallback = fallback
        self.keep = keep
        self.google = google
        self.bing = bing

    @property
    def failures(self) -> int:
        return self.google.failures

    def read(self, article: Article, media: str, url: str) -> Article:
        return sourced(article, media, *download(self.client, url, self.keep))

    def recover(self, article: Article, url: str) -> Article:
        media = article.source.media
        found = None
        try:
            found = self.read(article, media, url)
        except (OSError, httpx.HTTPError) as exc:
            logger.info("Download failed: %s", type(exc).__name__)
        if found and found.body:
            return found
        url = found.source.url if found else url
        fetched = sourced(article, media, url, self.fallback(url))
        return fetched if fetched.body else found or article

    def reprint(self, article: Article) -> Article | None:
        try:
            matches = self.bing.reprints(article)
        except (ValueError, httpx.HTTPError) as exc:
            logger.info("Bing lookup failed: %s", type(exc).__name__)
            return None
        for match in matches:
            try:
                found = self.read(article, match.source.media, match.source.url)
            except FETCH_ERRORS:
                continue
            if found.body:
                return found
        return None

    def enrich(self, article: Article) -> Article:
        url = article.source.url
        try:
            if urlsplit(url).hostname == HOST:
                direct = legacy(url)
                if not direct and (found := self.reprint(article)):
                    return found
                url = direct or self.google.decode(url)
            return self.recover(article, url)
        except FETCH_ERRORS as exc:
            logger.info("Using RSS fallback: %s", type(exc).__name__)
            return article
