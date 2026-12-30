import hashlib
import logging
import re
from collections.abc import Callable, Sequence
from datetime import date
from functools import lru_cache
from itertools import combinations
from math import sqrt

import jieba
import jieba.analyse
from rapidfuzz.fuzz import token_set_ratio

from safebasket.contracts.event import TIERS, ActiveEvent, Report, resonance_scale

jieba.setLogLevel(logging.WARNING)
MAX_GAP_DAYS = 7
COMPANY = r"股份|有限责任公司|有限公司|集团|公司"
GENERIC = re.compile(
    r"(?:[某一两二三四五六七八九十多]+[家个])?(?:涉事|某|当地|定点|生猪|自助|大型|连锁)*"
    r"(?:食品|肉制品|肉类|屠宰|加工|批发|农贸|生鲜|餐饮|水果|蔬菜)*(?:超市|企业|厂|场|市场|餐厅|饭店|商店|店|商行|摊位|食品)?"
)
HAN_WORD = re.compile(r"[\u4e00-\u9fff]{2,}")


@lru_cache(maxsize=2048)
def tokens(text: str) -> frozenset[str]:
    return frozenset(word for word in jieba.cut(text, HMM=False) if re.search(r"\w", word))


@lru_cache(maxsize=1)
def rarity() -> tuple[dict[str, float], float]:
    weights, median = jieba.analyse.default_tfidf.idf_loader.get_idf()
    return weights, median


def shared_rarity(a: str, b: str, place: str) -> float:
    weights, median = rarity()
    x, y = (
        {
            w: weights.get(w, median)
            for w in tokens(text)
            if HAN_WORD.fullmatch(w) and w not in place
        }
        for text in (a, b)
    )
    norm = sqrt(sum(v * v for v in x.values()) * sum(v * v for v in y.values()))
    return sum(x[w] ** 2 for w in x.keys() & y.keys()) / norm if norm else 0


def trade_names(report: Report) -> set[str]:
    place = [report.origin_location.province, report.origin_location.city]
    known = "|".join(re.escape(x) for p in place for x in (p, p.rstrip("省市")))
    names = {re.sub(rf"{known}|{COMPANY}", "", subject) for subject in report.subjects}
    return {name for name in names if len(name) > 1 and not GENERIC.fullmatch(name)}


def same_subject(a: Report, b: Report) -> bool:
    return any(x in y or y in x for x in trade_names(a) for y in trade_names(b))


def share_food(a: Report, b: Report) -> bool:
    return any(x in y or y in x for x in a.food_names for y in b.food_names)


def share_source(a: Report, b: Report) -> bool:
    return not {s.key for s in a.media_sources}.isdisjoint(s.key for s in b.media_sources)


def similarity(a: Report, b: Report) -> float:
    if (
        a.origin_location.adcode != b.origin_location.adcode
        or not share_food(a, b)
        or abs((a.incident_date - b.incident_date).days) > MAX_GAP_DAYS
        or (a.batch_id and b.batch_id and a.batch_id != b.batch_id)
    ):
        return 0
    if same_subject(a, b):
        return 1.5
    place = a.origin_location.province + a.origin_location.city
    title = shared_rarity(a.title_concise, b.title_concise, place)
    if a.hazard_type != b.hazard_type:
        return title if title >= 0.60 else 0
    if share_source(a, b):
        return 2
    if a.involved_volume_kg and a.involved_volume_kg == b.involved_volume_kg:
        return 1
    x, y = (frozenset(w for w in tokens(r.title_concise) if w not in place) for r in (a, b))
    ratio = token_set_ratio(" ".join(sorted(x)), " ".join(sorted(y))) / 100
    x = x | tokens(a.plain_summary_for_elderly)
    y = y | tokens(b.plain_summary_for_elderly)
    jaccard = len(x & y) / max(1, len(x | y))
    text = shared_rarity(
        a.title_concise + "\n" + a.plain_summary_for_elderly,
        b.title_concise + "\n" + b.plain_summary_for_elderly,
        place,
    )
    return max(
        ratio if ratio >= 0.62 else 0,
        jaccard if jaccard >= 0.38 else 0,
        title if title >= 0.40 else 0,
        text if text >= 0.50 else 0,
    )


def compatible(group: Sequence[Report]) -> bool:
    days = [r.incident_date for r in group]
    return (
        (max(days) - min(days)).days <= MAX_GAP_DAYS
        and len({r.batch_id for r in group if r.batch_id}) <= 1
        and (
            not any(r.distribution_plan for r in group)
            or len({tuple(sorted(r.food_names)) for r in group}) == 1
        )
        and all(share_food(a, b) for a, b in combinations(group, 2) if share_source(a, b))
    )


def link(reports: Sequence[Report]) -> list[list[Report]]:
    groups = {i: [i] for i in range(len(reports))}
    scored = [
        (similarity(reports[i], reports[j]), i, j) for i, j in combinations(range(len(reports)), 2)
    ]
    for _, i, j in sorted((edge for edge in scored if edge[0] > 0), key=lambda e: (-e[0], *e[1:])):
        merged = sorted({*groups[i], *groups[j]})
        if groups[i] is not groups[j] and compatible([reports[k] for k in merged]):
            for k in merged:
                groups[k] = merged
    return [[reports[k] for k in group] for i, group in groups.items() if group[0] == i]


def activate(r: Report, previous: ActiveEvent | None = None) -> ActiveEvent:
    origin = r.origin_location.adcode
    identity = "|".join(
        (origin, str(r.incident_date), r.food_names[0], r.hazard_type, r.title_concise)
    )
    if r.batch_id:
        identity += "|" + r.batch_id
    digest = hashlib.sha256(identity.encode()).hexdigest()[:12]
    event_id = previous.event_id if previous else f"evt_{r.incident_date:%Y%m%d}_{origin}_{digest}"
    reports: list[Report] = [previous, r] if previous else [r]
    sources = {s.key: s for report in reports for s in report.media_sources}
    volume = max(
        (x.involved_volume_kg for x in reports if x.involved_volume_kg is not None), default=None
    )
    tier = max((x.volume_tier for x in reports), key=lambda t: TIERS[t])
    destinations = {
        d.adcode: d for x in reports for d in x.explicit_destinations if d.adcode != origin
    }
    published = {s.url: s.published_at for s in sources.values()}
    plan = max(
        (x.distribution_plan for x in reports if x.distribution_plan),
        key=lambda p: published[p.source_url],
        default=None,
    )
    controls: dict[str, str] = {}
    for report in reports:
        for code, url in report.destination_control_sources.items():
            if code not in controls or published[url] < published[controls[code]]:
                controls[code] = url
    level = max(x.supply_chain_level for x in reports)
    if destinations and level == "L1":
        level = "L2"
    weighted, scale = resonance_scale(sources.values(), volume, tier, level)
    seizure = min(
        (
            x.exposure_or_seizure_date
            for x in reports
            if x.is_seized_or_recalled and x.exposure_or_seizure_date
        ),
        default=None,
    )
    primary = max(
        reports, key=lambda x: (x.confidence, max(s.published_at for s in x.media_sources))
    )
    return ActiveEvent.model_validate(
        {
            **primary.model_dump(),
            "event_id": event_id,
            "scale": scale,
            "weighted_score": weighted,
            "media_sources": [sources[k] for k in sorted(sources)],
            "involved_volume_kg": volume,
            "volume_tier": tier,
            "incident_date": min(x.incident_date for x in reports),
            "exposure_or_seizure_date": seizure or primary.exposure_or_seizure_date,
            "is_seized_or_recalled": bool(seizure),
            "confirmed_no_distribution": all(x.confirmed_no_distribution for x in reports),
            "batch_id": r.batch_id or (previous.batch_id if previous else None),
            "explicit_destinations": [destinations[k] for k in sorted(destinations)],
            "destination_control_sources": controls,
            "distribution_plan": plan,
            "foods": [food for x in reports for food in x.foods],
            "subjects": list(dict.fromkeys(s for x in reports for s in x.subjects)),
            "hazard_severity": max(x.hazard_severity for x in reports),
            "supply_chain_level": level,
        }
    )


def aggregate(
    events: list[ActiveEvent],
    reports: list[Report],
    suppressed: set[str],
    today: date,
    significant: Callable[[ActiveEvent], bool],
) -> list[ActiveEvent]:
    indexed: dict[str, ActiveEvent] = {}
    ordered = [
        *sorted(events, key=lambda e: (e.incident_date, e.event_id)),
        *sorted(reports, key=lambda r: (r.incident_date, r.title_concise)),
    ]
    for first, *rest in link(ordered):
        event = first if isinstance(first, ActiveEvent) else activate(first)
        for report in rest:
            event = activate(report, event)
        if event.event_id in indexed:
            identity = "|".join([event.event_id, *event.food_names])
            event.event_id = (
                event.event_id[:-12] + hashlib.sha256(identity.encode()).hexdigest()[:12]
            )
        indexed[event.event_id] = event
    return [
        e
        for key, e in sorted(indexed.items())
        if key not in suppressed
        and (
            (
                today
                - (e.distribution_plan.last_release if e.distribution_plan else e.incident_date)
            ).days
            <= 60
            or significant(e)
        )
    ]
