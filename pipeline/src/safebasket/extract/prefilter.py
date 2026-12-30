import re
from datetime import datetime, timedelta
from typing import Self

import jieba
from pydantic import Field, model_validator
from rapidfuzz.fuzz import token_set_ratio

from safebasket.contracts.event import Article, batch_number
from safebasket.contracts.reference import Contract

from .evidence import is_export_return, timeline

MIN_AGE_HOURS = 72


class Rules(Contract):
    queries: dict[str, str] = Field(min_length=1)
    backup: dict[str, str]
    noise: str
    foreign: str
    domestic: str

    @model_validator(mode="after")
    def paired(self) -> Self:
        if self.backup.keys() != self.queries.keys():
            raise ValueError("Every query needs exactly one backup")
        if any(re.search(r'["()]|\bOR\b', query) for query in self.backup.values()):
            raise ValueError("Backup queries must be plain keywords")
        return self


def usable(article: Article) -> bool:
    snippet = article.snippet.removesuffix(article.source.media).replace(article.title, "")
    return bool(article.body) or len(re.findall(r"[\u4e00-\u9fff]", article.title + snippet)) >= 30


def reviewable(article: Article, city_names: tuple[str, ...]) -> bool:
    evidence = article.evidence
    return bool(timeline(evidence, article.source.published_at).events) and (
        not city_names or is_export_return(evidence) or any(name in evidence for name in city_names)
    )


def cluster(
    articles: list[Article],
    seen: set[str],
    rules: Rules,
    now: datetime,
    city_names: tuple[str, ...] = (),
    hours: int = MIN_AGE_HOURS,
) -> list[list[Article]]:
    groups: dict[tuple[str, str | None], list[Article]] = {}
    locations: dict[tuple[str, str | None], set[str]] = {}
    unique = seen.copy()
    for article in sorted(
        articles,
        key=lambda a: (a.source.weight, len(a.body), len(a.snippet), a.timestamp),
        reverse=True,
    ):
        if article.source.key in unique or not timedelta() <= now - article.timestamp <= timedelta(
            hours=max(hours, MIN_AGE_HOURS)
        ):
            continue
        unique.add(article.source.key)
        if re.search(rules.noise, article.title):
            continue
        text = article.title + article.snippet
        if (
            re.search(rules.foreign, article.title)
            and not re.search(rules.domestic, text)
            and not any(name in text for name in city_names)
        ):
            continue
        title = " ".join(w for w in jieba.cut(article.title, HMM=False) if re.search(r"\w", w))
        if not title:
            continue
        places = {name for name in city_names if name in article.title}
        batch = batch_number(article.evidence)
        key = next(
            (
                k
                for k in groups
                if not (places and locations[k] and places.isdisjoint(locations[k]))
                and k[1] == batch
                and token_set_ratio(k[0], title) >= 78
            ),
            (title, batch),
        )
        groups.setdefault(key, []).append(article)
        locations.setdefault(key, set()).update(places)
    return sorted(
        groups.values(), key=lambda group: len(group) * group[0].source.weight, reverse=True
    )
