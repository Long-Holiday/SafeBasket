from collections import defaultdict
from collections.abc import Iterable

from safebasket.contracts.board import (
    Company,
    CompanyProfile,
    Mention,
    OfficialNotice,
    identifiable,
    is_producer,
    same_food,
    trade_name,
)
from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.reference import NATION

from .places import Gazetteer


def full_names(subjects: Iterable[str]) -> list[str]:
    names = [name for name in dict.fromkeys(map(trade_name, subjects)) if identifiable(name)]
    return [name for name in names if not any(name != other and name in other for other in names)]


def companies(
    events: list[ActiveEvent],
    notices: list[OfficialNotice],
    profiles: list[CompanyProfile],
    gazetteer: Gazetteer,
) -> list[Company]:
    mentions: dict[str, list[Mention]] = defaultdict(list)
    foods: dict[str, list[str]] = defaultdict(list)
    known = {trade_name(profile.name): profile for profile in profiles}
    adcodes: dict[str, str] = {}

    def place(name: str, province: str | None, scene: str | None) -> None:
        address = known[name].address if name in known else None
        city = (
            gazetteer.locate(name)
            or (gazetteer.locate(address) if address else None)
            or gazetteer.locate(name, province)
        )
        if adcode := city.adcode if city else None if is_producer(name) else scene:
            adcodes.setdefault(name, adcode)

    for event in events:
        origin = event.origin_location
        scene = None if origin == NATION else origin.adcode
        source = max(event.media_sources, key=lambda s: (s.weight, s.published_at, s.url))
        for name in full_names(event.subjects):
            place(name, origin.province, scene)
            mentions[name].append(
                Mention(
                    title=event.title_concise,
                    is_dated=True,
                    source=source,
                )
            )
            foods[name] += event.food_names
    for notice in notices:
        issuer = gazetteer.locate(notice.issuer)
        for finding in notice.findings:
            name = trade_name(finding.company)
            place(name, gazetteer.province(notice.issuer), issuer.adcode if issuer else None)
            mention = Mention(
                title=notice.title,
                is_dated=notice.is_dated,
                source=notice.source,
            )
            if notice.source.url not in {m.source.url for m in mentions[name]}:
                mentions[name].append(mention)
            if finding.food:
                foods[name].append(finding.food)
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
                adcode=adcodes.get(name),
                mentions=sorted(
                    found, key=lambda m: (m.source.published_at, m.title), reverse=True
                ),
                foods=list(dict.fromkeys(foods[name])),
                failures=failures,
                products=products,
                products_url=profile.products_url if profile and products else None,
            )
        )
    listed.sort(key=lambda c: c.name)
    listed.sort(key=lambda c: c.mentions[0].source.published_at, reverse=True)
    return sorted(listed, key=lambda c: not (c.foods or c.failures or c.products))
