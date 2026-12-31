import logging
from datetime import datetime

import httpx
from pydantic import ValidationError

from safebasket.contracts.board import Page
from safebasket.contracts.budget import Budget

ENDPOINT = "https://api.deepseek.com/v1/tools/search"
CNY_PER_SEARCH = 0.005
TIMEOUT_SECONDS = 35
MAX_FAILURES = 3
RESULTS = 8
logger = logging.getLogger(__name__)


class DeepSeekSearch:
    def __init__(self, client: httpx.Client, api_key: str, budget: Budget):
        self.client = client
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.budget = budget
        self.failures = 0

    def __call__(self, query: str) -> list[Page] | None:
        if self.failures >= MAX_FAILURES or not self.budget.reserve(CNY_PER_SEARCH):
            return None
        try:
            response = self.client.post(
                ENDPOINT,
                headers=self.headers,
                json={"query": query, "count": RESULTS},
                timeout=TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            results = response.json()["results"]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            self.budget.refund(CNY_PER_SEARCH)
            self.failures += 1
            logger.warning("DeepSeek Search failed: %s", type(exc).__name__)
            return None
        self.failures = 0
        if not results:
            self.budget.refund(CNY_PER_SEARCH)
        return [page for result in results if (page := parse(result))]


def parse(result: dict[str, str | None]) -> Page | None:
    try:
        stamp = result.get("date")
        return Page.model_validate(
            {
                "title": result["title"],
                "url": result["url"],
                "text": result["summary"],
                "published_at": datetime.fromisoformat(stamp).date() if stamp else None,
            }
        )
    except (KeyError, ValueError, ValidationError):
        return None
