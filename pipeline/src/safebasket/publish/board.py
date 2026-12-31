from collections import defaultdict
from collections.abc import Iterable

from safebasket.contracts.board import (
    Company,
    CompanyProfile,
    Mention,
    UndatedNotice,
    identifiable,
    same_food,
)
from safebasket.contracts.event import ActiveEvent


def full_names(subjects: Iterable[str]) -> list[str]:
    names = [name for name in dict.fromkeys(subjects) if identifiable(name)]
    return [name for name in names if not any(name != other and name in other for other in names)]


def companies(
    events: list[ActiveEvent], notices: list[UndatedNotice], profiles: list[CompanyProfile]
) -> list[Company]:
    mentions: dict[str, list[Mention]] = defaultdict(list)
    foods: dict[str, list[str]] = defaultdict(list)
    for event in events:
        source = max(event.media_sources, key=lambda s: (s.weight, s.published_at, s.url))
        for name in full_names(event.subjects):
            mentions[name].append(
                Mention(
                    title=event.title_concise,
                    day=event.incident_date,
                    is_dated=True,
                    source=source,
                )
            )
            foods[name] += event.food_names
    for notice in notices:
        for finding in notice.findings:
            mention = Mention(
                title=notice.title,
                day=notice.source.published_at,
                is_dated=False,
                source=notice.source,
            )
            if mention not in mentions[finding.company]:
                mentions[finding.company].append(mention)
            if finding.food:
                foods[finding.company].append(finding.food)
    known = {profile.name: profile for profile in profiles}
    listed = []
    for name, found in mentions.items():
        profile = known.get(name)
        failures = (
            [f for f in profile.failures if not any(same_food(f.food, x) for x in foods[name])]
            if profile
            else []
        )
        failed = [*foods[name], *(failure.food for failure in failures)]
        products = (
            [p for p in profile.products if not any(same_food(p, x) for x in failed)]
            if profile
            else []
        )
        listed.append(
            Company(
                name=name,
                mentions=sorted(found, key=lambda m: (m.day, m.title), reverse=True),
                foods=list(dict.fromkeys(foods[name])),
                failures=failures,
                products=products,
                products_url=profile.products_url if profile and products else None,
            )
        )
    listed.sort(key=lambda c: c.name)
    listed.sort(key=lambda c: c.mentions[0].day, reverse=True)
    return sorted(listed, key=lambda c: not (c.foods or c.failures or c.products))
