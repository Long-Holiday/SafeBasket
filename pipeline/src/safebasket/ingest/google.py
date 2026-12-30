import base64
import re
from datetime import datetime, timedelta
from functools import partial
from urllib.parse import urlsplit

import httpx
from googlenewsdecoder import GoogleDecoder

from safebasket.contracts.event import CST, clean_url

from .throttle import Throttle

HOST = "news.google.com"
SLICE_DAYS = 5


def spans(now: datetime, hours: int) -> list[str]:
    days = hours // 24
    if days <= SLICE_DAYS:
        return [f"when:{days}d"]
    today = now.astimezone(CST).date()
    bounds = [*range(days, 0, -SLICE_DAYS), -1]
    return [
        f"after:{today - timedelta(days=start)} before:{today - timedelta(days=end)}"
        for start, end in zip(bounds, bounds[1:], strict=False)
    ]


def legacy(url: str) -> str | None:
    token = urlsplit(url).path.split("/")[-1]
    try:
        match = re.search(rb"https?://[\x21-\x7e]+", base64.urlsafe_b64decode(token + "==="))
        if match:
            return clean_url(match[0].decode("ascii"))
    except ValueError:
        pass
    return None


class Google:
    def __init__(self, client: httpx.Client, decoder: GoogleDecoder):
        self.client = client
        self.decoder = decoder
        self.throttle = Throttle("google.com", interval=6, attempts=3)
        self.throttle.attach(client)
        self.throttle.attach(decoder.client)
        self.failures = 0

    def fetch(self, query: str, span: str) -> bytes:
        response = self.client.get(
            f"https://{HOST}/rss/search",
            params={
                "q": f"{query} {span}",
                "hl": "zh-CN",
                "gl": "CN",
                "ceid": "CN:zh-Hans",
            },
        )
        response.raise_for_status()
        return response.content

    def resolve(self, url: str) -> str:
        result = self.decoder.decode_google_news_url(url)
        if not result.get("decoded_url"):
            raise ValueError(result.get("message"))
        return clean_url(result["decoded_url"])

    def search(self, query: str, span: str) -> bytes:
        return self.throttle.run(partial(self.fetch, query, span))

    def decode(self, url: str) -> str:
        if self.failures >= 5:
            raise ValueError("Google decoding circuit open")
        self.failures += 1
        decoded = self.throttle.run(partial(self.resolve, url))
        self.failures = 0
        return decoded
