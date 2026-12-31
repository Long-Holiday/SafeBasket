import logging
import re

import httpx

from safebasket.contracts.budget import Budget

ENDPOINT = "https://api.deepseek.com/v1/tools/fetch"
CNY_PER_PAGE = 0.005
TIMEOUT_SECONDS = 35
MAX_FAILURES = 3
logger = logging.getLogger(__name__)


def prose(markdown: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", markdown)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\*\*|__|`|\\(?=[^\w\s])", "", text)
    lines = (re.sub(r"^(?:#+|>|[-*+])\s+", "", line.strip()) for line in text.splitlines())
    return "\n".join(line for line in lines if line.startswith("|") or re.search("[。；]", line))


class DeepSeekFetch:
    def __init__(self, client: httpx.Client, api_key: str, budget: Budget):
        self.client = client
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.budget = budget
        self.failures = 0

    def __call__(self, url: str) -> str:
        if self.failures >= MAX_FAILURES or not self.budget.reserve(CNY_PER_PAGE):
            return ""
        try:
            response = self.client.post(
                ENDPOINT, headers=self.headers, json={"url": url}, timeout=TIMEOUT_SECONDS
            )
        except httpx.HTTPError as exc:
            self.failures += 1
            logger.warning("DeepSeek Fetch failed: %s", type(exc).__name__)
            return ""
        if response.status_code == 200:
            self.failures = 0
            return prose(response.json()["content"])
        self.budget.refund(CNY_PER_PAGE)
        logger.info("DeepSeek Fetch HTTP %s", response.status_code)
        if response.status_code in (401, 402):
            self.failures = MAX_FAILURES
        elif response.status_code == 429 or response.status_code >= 500:
            self.failures += 1
        else:
            self.failures = 0
        return ""
