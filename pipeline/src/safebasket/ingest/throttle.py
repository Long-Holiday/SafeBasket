import logging
import random
import time
from collections.abc import Callable
from typing import Any

import httpx

COOLDOWN_SECONDS = 60.0
MAX_COOLDOWN_SECONDS = 900.0
BUDGET_SECONDS = 3600.0
logger = logging.getLogger(__name__)


class RateLimited(httpx.HTTPError):
    pass


def is_limited(response: httpx.Response) -> bool:
    return response.status_code in (429, 503) or "/sorry/" in response.headers.get("location", "")


class Throttle:
    def __init__(self, domain: str, interval: float, attempts: int) -> None:
        self.domain = domain
        self.interval = interval
        self.attempts = attempts
        self.next_request = 0.0
        self.deadline = time.monotonic() + BUDGET_SECONDS
        self.strikes = 0
        self.limited = False

    def attach(self, client: httpx.Client) -> None:
        hooks: dict[str, list[Callable[..., Any]]] = client.event_hooks
        client.event_hooks = {
            "request": [*hooks["request"], self.pace],
            "response": [*hooks["response"], self.inspect],
        }

    def covers(self, url: httpx.URL) -> bool:
        return f".{url.host}".endswith(f".{self.domain}")

    def pace(self, request: httpx.Request) -> None:
        if not self.covers(request.url):
            return
        now = time.monotonic()
        start = max(now, self.next_request)
        if start > self.deadline:
            raise RateLimited(f"{self.domain} request budget exhausted")
        time.sleep(start - now)
        self.next_request = start + self.interval * random.uniform(1, 1.5)

    def inspect(self, response: httpx.Response) -> None:
        if not self.covers(response.request.url) or not is_limited(response):
            return
        retry_after = response.headers.get("retry-after", "")
        cooldown = max(
            min(COOLDOWN_SECONDS * 2**self.strikes, MAX_COOLDOWN_SECONDS),
            float(retry_after) if retry_after.isdecimal() else 0.0,
        )
        self.strikes += 1
        self.limited = True
        self.next_request = time.monotonic() + cooldown
        logger.warning(
            "%s HTTP %s, cooling down %.0fs", self.domain, response.status_code, cooldown
        )
        raise RateLimited(f"HTTP {response.status_code}")

    def run[T](self, operation: Callable[[], T]) -> T:
        attempt = 0
        while True:
            attempt += 1
            self.limited = False
            try:
                result = operation()
            except (httpx.HTTPError, ValueError):
                if not self.limited or attempt == self.attempts:
                    raise
            else:
                self.strikes = 0
                return result
