import hashlib
import logging
import math
import re
from collections.abc import Callable
from datetime import date
from functools import lru_cache
from typing import get_args

import jieba
from rapidfuzz.fuzz import token_set_ratio

from safebasket.contracts.event import ActiveEvent, Report, Tier

jieba.setLogLevel(logging.WARNING)
TIERS = dict(zip(get_args(Tier), (0.30, 0.55, 0.85, 1.15), strict=True))


@lru_cache(maxsize=2048)
def tokens(text: str) -> frozenset[str]:
    return frozenset(word for word in jieba.cut(text, HMM=False) if re.search(r"\w", word))


def similarity(a: Report, b: Report) -> float:
    if (
        a.origin_location.adcode != b.origin_location.adcode
        or a.hazard_type != b.hazard_type
        or a.food_categories[0] != b.food_categories[0]
        or abs((a.incident_date - b.incident_date).days) > 7
        or (a.batch_id and b.batch_id and a.batch_id != b.batch_id)
    ):
        return 0
    if {s.key for s in a.media_sources} & {s.key for s in b.media_sources}:
        return 2
    if (
        a.food_categories[0] in ("leafy_veg", "storable_produce", "aquatic")
        and a.specific_foods
        and b.specific_foods
        and not any(x in y or y in x for x in a.specific_foods for y in b.specific_foods)
    ):
        return 0
    x, y = tokens(a.title_concise), tokens(b.title_concise)
    ratio = token_set_ratio(" ".join(sorted(x)), " ".join(sorted(y))) / 100
    x = x | tokens(a.plain_summary_for_elderly)
    y = y | tokens(b.plain_summary_for_elderly)
    jaccard = len(x & y) / max(1, len(x | y))
    return max(ratio if ratio >= 0.62 else 0, jaccard if jaccard >= 0.38 else 0)


def activate(r: Report, previous: ActiveEvent | None = None) -> ActiveEvent:
    origin = r.origin_location.adcode
    identity = "|".join(
        (origin, str(r.incident_date), r.food_categories[0], r.hazard_type, r.title_concise)
    )
    if r.batch_id:
        identity += "|" + r.batch_id
    digest = hashlib.sha256(identity.encode()).hexdigest()[:12]
    event_id = previous.event_id if previous else f"evt_{r.incident_date:%Y%m%d}_{origin}_{digest}"
    reports: list[Report] = [previous, r] if previous else [r]
    sources = {s.key: s for report in reports for s in report.media_sources}
    weighted = round(sum({s.media: s.weight for s in sources.values()}.values()), 3)
    resonance = min(math.log1p(weighted) / math.log(26), 1.2)
    volume = max(
        (x.involved_volume_kg for x in reports if x.involved_volume_kg is not None), default=None
    )
    tier = max((x.volume_tier for x in reports), key=lambda t: TIERS[t])
    if volume is not None:
        scale = 0.7 * min(1.35, max(0.25, math.log10(volume + 10) / 5)) + 0.3 * resonance
    else:
        scale = 0.45 * TIERS[tier] + 0.55 * resonance
    destinations = {
        d.adcode: d for x in reports for d in x.explicit_destinations if d.adcode != origin
    }
    level = max(x.supply_chain_level for x in reports)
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
            "food_categories": list(dict.fromkeys(f for x in reports for f in x.food_categories)),
            "specific_foods": sorted({f for x in reports for f in x.specific_foods}),
            "hazard_severity": max(x.hazard_severity for x in reports),
            "supply_chain_level": "L2" if destinations and level == "L1" else level,
        }
    )


def aggregate(
    events: list[ActiveEvent],
    reports: list[Report],
    suppressed: set[str],
    today: date,
    significant: Callable[[ActiveEvent], bool],
) -> list[ActiveEvent]:
    indexed = {e.event_id: e for e in events}
    for report in sorted(reports, key=lambda r: (r.incident_date, r.title_concise)):
        match = max(indexed.values(), key=lambda e: similarity(e, report), default=None)
        previous = match if match and similarity(match, report) > 0 else None
        event = activate(report, previous)
        if previous is None and event.event_id in indexed:
            identity = "|".join([event.event_id, *event.specific_foods])
            event.event_id = (
                event.event_id[:-12] + hashlib.sha256(identity.encode()).hexdigest()[:12]
            )
        indexed[event.event_id] = event
    return [
        e
        for key, e in sorted(indexed.items())
        if key not in suppressed and ((today - e.incident_date).days <= 60 or significant(e))
    ]
