import logging
import random
import time
from collections.abc import Callable
from typing import Any

import httpx

INTERVAL_SECONDS = 6.0
COOLDOWN_SECONDS = 60.0
MAX_COOLDOWN_SECONDS = 900.0
BUDGET_SECONDS = 3600.0
ATTEMPTS = 3
logger = logging.getLogger(__name__)


class RateLimited(httpx.HTTPError):
    pass


def is_google(url: httpx.URL) -> bool:
    return f".{url.host}".endswith(".google.com")


def is_limited(response: httpx.Response) -> bool:
    return response.status_code in (429, 503) or "/sorry/" in response.headers.get("location", "")


class GoogleThrottle:
    def __init__(self) -> None:
        self.next_request = 0.0
        self.deadline = time.monotonic() + BUDGET_SECONDS
        self.strikes = 0
        self.limited = False

    @property
    def hooks(self) -> dict[str, list[Callable[..., Any]]]:
        return {"request": [self.pace], "response": [self.inspect]}

    def pace(self, request: httpx.Request) -> None:
        if not is_google(request.url):
            return
        now = time.monotonic()
        start = max(now, self.next_request)
        if start > self.deadline:
            raise RateLimited("Google request budget exhausted")
        time.sleep(start - now)
        self.next_request = start + INTERVAL_SECONDS * random.uniform(1, 1.5)

    def inspect(self, response: httpx.Response) -> None:
        if not is_google(response.request.url) or not is_limited(response):
            return
        retry_after = response.headers.get("retry-after", "")
        cooldown = max(
            min(COOLDOWN_SECONDS * 2**self.strikes, MAX_COOLDOWN_SECONDS),
            float(retry_after) if retry_after.isdecimal() else 0.0,
        )
        self.strikes += 1
        self.limited = True
        self.next_request = time.monotonic() + cooldown
        logger.warning("Google HTTP %s, cooling down %.0fs", response.status_code, cooldown)
        raise RateLimited(f"HTTP {response.status_code}")

    def run[T](self, operation: Callable[[], T]) -> T:
        attempt = 0
        while True:
            attempt += 1
            self.limited = False
            try:
                result = operation()
            except (httpx.HTTPError, ValueError):
                if not self.limited or attempt == ATTEMPTS:
                    raise
            else:
                self.strikes = 0
                return result
