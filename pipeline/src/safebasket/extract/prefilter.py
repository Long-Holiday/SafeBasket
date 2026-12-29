import re
from datetime import datetime, timedelta

import jieba
from pydantic import Field
from rapidfuzz.fuzz import token_set_ratio

from safebasket.contracts.event import Article
from safebasket.contracts.reference import Contract


class Rules(Contract):
    queries: dict[str, str] = Field(min_length=6, max_length=6)
    noise: str
    foreign: str
    domestic: str


def usable(article: Article) -> bool:
    return (
        bool(article.body)
        or len(
            re.findall(
                r"[\u4e00-\u9fff]", article.title + article.snippet.replace(article.title, "")
            )
        )
        >= 30
    )


def cluster(
    articles: list[Article],
    seen: set[str],
    rules: Rules,
    now: datetime,
    city_names: tuple[str, ...] = (),
) -> list[list[Article]]:
    groups: dict[str, list[Article]] = {}
    locations: dict[str, set[str]] = {}
    unique = seen.copy()
    for article in sorted(
        articles,
        key=lambda a: (a.source.weight, len(a.body), len(a.snippet), a.timestamp),
        reverse=True,
    ):
        if article.source.key in unique or not timedelta() <= now - article.timestamp <= timedelta(
            hours=72
        ):
            continue
        unique.add(article.source.key)
        if re.search(rules.noise, article.title):
            continue
        if re.search(rules.foreign, article.title) and not re.search(
            rules.domestic, article.title + article.snippet
        ):
            continue
        title = " ".join(w for w in jieba.cut(article.title, HMM=False) if re.search(r"\w", w))
        if not title:
            continue
        places = {name for name in city_names if name in article.title}
        key = next(
            (
                k
                for k in groups
                if not (places and locations[k] and places.isdisjoint(locations[k]))
                and token_set_ratio(k, title) >= 78
            ),
            title,
        )
        groups.setdefault(key, []).append(article)
        locations.setdefault(key, set()).update(places)
    return sorted(
        groups.values(), key=lambda group: len(group) * group[0].source.weight, reverse=True
    )
