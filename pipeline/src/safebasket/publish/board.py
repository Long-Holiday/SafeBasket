import logging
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
from safebasket.contracts.reference import NATION, City

from .places import NATIONAL_SEAT, Gazetteer

logger = logging.getLogger(__name__)


def full_names(subjects: Iterable[str]) -> list[str]:
    names = [name for name in dict.fromkeys(map(trade_name, subjects)) if identifiable(name)]
    return [name for name in names if not any(name != other and name in other for other in names)]


def stated_city(
    name: str, address: str | None, region: str | None, gazetteer: Gazetteer
) -> City | None:
    if city := gazetteer.locate(name) or (gazetteer.locate(address) if address else None):
        return city
    if province := gazetteer.province(name) or (gazetteer.province(address) if address else None):
        return gazetteer.locate_abbreviated(name, province) or gazetteer.capitals[province]
    nearby = gazetteer.locate_abbreviated(name, region) if region else None
    return nearby or (gazetteer.locate_abbreviated(name) if is_producer(name) else None)


def companies(
    events: list[ActiveEvent],
    notices: list[OfficialNotice],
    profiles: list[CompanyProfile],
    gazetteer: Gazetteer,
) -> list[Company]:
    mentions: dict[str, list[Mention]] = defaultdict(list)
    foods: dict[str, list[str]] = defaultdict(list)
    known = {trade_name(profile.name): profile for profile in profiles}
    stated: dict[str, str] = {}
    assumed: dict[str, str] = {}

    def place(name: str, region: str | None, scene: str | None) -> None:
        address = known[name].address if name in known else None
        if city := stated_city(name, address, region, gazetteer):
            stated.setdefault(name, city.adcode)
        elif scene:
            assumed.setdefault(name, scene)

    for event in events:
        origin = event.origin_location
        scene = (gazetteer.capitals[NATIONAL_SEAT] if origin == NATION else origin).adcode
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
        issuer = gazetteer.regulator_seat(notice.issuer)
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
    adcodes = assumed | stated
    if unplaced := mentions.keys() - adcodes.keys():
        logger.warning("Companies without a known regulator city left out: %s", sorted(unplaced))
    for name, adcode in adcodes.items():
        found = mentions[name]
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
                adcode=adcode,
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
