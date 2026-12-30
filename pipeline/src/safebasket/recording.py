import gzip
import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any

from pydantic import AwareDatetime

from .contracts.event import Article, Incident
from .contracts.reference import City, Contract, Storage
from .extract.deepseek_client import InvalidExtraction, Refused, Unavailable, parse_result
from .ingest.feed import parse_rss
from .state.repository import Snapshot


class Inputs(Contract):
    now: AwareDatetime
    state: Snapshot
    feed_count: int
    failed_feeds: int
    hours: int = 24


class Enrichment(Contract):
    key: str
    article: Article
    failures: int


class Recorder:
    def __init__(self, path: Path):
        path.mkdir(parents=True, exist_ok=False)
        self.path = path
        self.rss = path / "rss"
        self.rss.mkdir()
        self.pages = path / "pages"
        self.pages.mkdir()
        (path / "enriched.jsonl").touch()
        (path / "llm.jsonl").touch()

    def start(
        self, now: datetime, state: Snapshot, feed_count: int, failures: int, hours: int
    ) -> None:
        inputs = Inputs(
            now=now, state=state, feed_count=feed_count, failed_feeds=failures, hours=hours
        )
        (self.path / "inputs.json").write_text(inputs.model_dump_json(), encoding="utf-8")

    def article(self, original: Article, article: Article, failures: int) -> None:
        entry = Enrichment(key=original.source.key, article=article, failures=failures)
        with (self.path / "enriched.jsonl").open("a", encoding="utf-8") as log:
            print(entry.model_dump_json(), file=log)

    def page(self, url: str, content: bytes) -> None:
        name = hashlib.sha256(url.encode()).hexdigest()
        (self.pages / f"{name}.html.gz").write_bytes(gzip.compress(content, mtime=0))
        with (self.path / "pages.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps({"url": url, "file": f"{name}.html.gz"}), file=log)

    def completion(self, key: str, request: bytes, response: bytes) -> None:
        entry = {"key": key, "request": json.loads(request), "response": json.loads(response)}
        with (self.path / "llm.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps(entry, ensure_ascii=False, separators=(",", ":")), file=log)


class Replay:
    def __init__(self, path: Path, cities: dict[str, City], reextract: bool = False):
        self.reextract = reextract
        self.inputs = Inputs.model_validate_json((path / "inputs.json").read_bytes())
        feeds = sorted((path / "rss").glob("*.xml"))
        primary = [feed for feed in feeds if not feed.name.endswith(".bing.xml")]
        if len(primary) + self.inputs.failed_feeds != self.inputs.feed_count:
            raise ValueError("Incomplete RSS recording")
        self.articles = [article for feed in feeds for article in parse_rss(feed.read_bytes())]
        self.enriched: dict[str, Enrichment] = {}
        with (path / "enriched.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                item = Enrichment.model_validate_json(line)
                self.enriched[item.key] = item
        self.responses: dict[str, list[dict[str, Any]]] = defaultdict(list)
        with (path / "llm.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                self.responses[row["key"]].append(row)
        self.cities = cities
        self.failures = 0
        self.calls = 0
        self.tokens = 0

    def enrich(self, article: Article) -> Article:
        entry = self.enriched.get(article.source.key)
        if not entry:
            if self.reextract:
                return article
            raise ValueError(f"No recorded article for {article.source.key}")
        self.failures = entry.failures
        return entry.article

    def extract(
        self, article: Article, today: date, known: Mapping[str, Storage]
    ) -> list[Incident]:
        attempts = self.responses.get(article.source.key)
        if not attempts:
            raise Unavailable(f"No recorded response for {article.source.key}")
        for attempt in attempts:
            message = attempt["request"]["messages"][-1]["content"]
            sent = json.loads(message.partition("\n")[0])
            if (
                sent["title"] != article.title
                or sent["text"] != (article.body or article.snippet)
                or sent["published_cst"] != str(article.source.published_at)
                or sent["media"] != article.source.media
            ):
                raise ValueError(f"Recording input mismatch for {article.source.key}")
            answer = attempt["response"]
            self.calls += 1
            if "error" in answer:
                raise Refused(str(answer["error"]))
            self.tokens += (answer.get("usage") or {}).get("total_tokens", 0)
            choices = answer["choices"]
            content = choices[0]["message"]["content"] if choices else ""
            try:
                return parse_result(content or "", article, today, self.cities, known)
            except ValueError:
                continue
        raise InvalidExtraction("No valid recorded response")
