import re
import unicodedata
from datetime import timedelta
from functools import partial

import httpx

from safebasket.contracts.event import Article

from .feed import parse_rss
from .throttle import Throttle


def headline(title: str) -> str:
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", title)).lower()


class Bing:
    def __init__(self, client: httpx.Client):
        self.client = client
        self.throttle = Throttle("bing.com", interval=2, attempts=1)
        self.throttle.attach(client)
        self.failures = 0

    def fetch(self, query: str, window: dict[str, str]) -> bytes:
        response = self.client.get(
            "https://www.bing.com/news/search",
            params={"q": query, "format": "rss", "mkt": "zh-HK", **window},
        )
        response.raise_for_status()
        return response.content

    def search(self, query: str, hours: int | None = None) -> bytes:
        if self.failures >= 3:
            raise ValueError("Bing circuit open")
        window = {"qft": f'interval="{7 if hours <= 24 else 8}"'} if hours else {}
        self.failures += 1
        content = self.throttle.run(partial(self.fetch, query, window))
        self.failures = 0
        return content

    def reprints(self, article: Article) -> list[Article]:
        return [
            match
            for match in parse_rss(self.search(article.title))
            if headline(match.title) == headline(article.title)
            and abs(match.timestamp - article.timestamp) <= timedelta(days=2)
            and match.source.weight >= article.source.weight
        ][:3]
