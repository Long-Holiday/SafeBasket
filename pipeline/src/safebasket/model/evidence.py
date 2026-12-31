import math
from collections import defaultdict
from collections.abc import Iterable
from datetime import date
from typing import NamedTuple

from safebasket.contracts.event import ActiveEvent, Source, activate, resonance_scale, volume_scale
from safebasket.contracts.reference import MediaCoverageParams, Parameters, Storage


def as_of_events(events: list[ActiveEvent], as_of: date) -> list[ActiveEvent]:
    visible: dict[str, ActiveEvent] = {}
    for event in events:
        if event.incident_date > as_of:
            continue
        sources = [s for s in event.media_sources if s.published_at <= as_of]
        if not sources:
            continue
        control = event.exposure_or_seizure_date
        future_control = control is not None and control > as_of
        if future_control or len(sources) != len(event.media_sources):
            urls = {s.url for s in sources}
            plan = event.distribution_plan
            weighted, scale = resonance_scale(
                sources, event.involved_volume_kg, event.volume_tier, event.supply_chain_level
            )
            event = event.model_copy(
                update={
                    "media_sources": sources,
                    "distribution_plan": plan if plan and plan.source_url in urls else None,
                    "destination_control_sources": {
                        code: url
                        for code, url in event.destination_control_sources.items()
                        if url in urls
                    },
                    "weighted_score": weighted,
                    "scale": scale,
                    "is_seized_or_recalled": event.is_seized_or_recalled and not future_control,
                    "exposure_or_seizure_date": None if future_control else control,
                    "confirmed_no_distribution": event.confirmed_no_distribution
                    and not future_control,
                }
            )
        previous = visible.get(event.event_id)
        visible[event.event_id] = activate(event, previous) if previous else event
    return list(visible.values())


def media_coverage_score(media_sources: Iterable[Source], cfg: MediaCoverageParams) -> float:
    unique = {s.key: s for s in media_sources}.values()
    by_media: dict[str, tuple[float, int]] = defaultdict(lambda: (0.0, 0))
    days: set[date] = set()
    for s in unique:
        _, count = by_media[s.media]
        by_media[s.media] = (s.weight, count + 1)
        days.add(s.published_at)
    if not by_media:
        return 0.0
    base = sum(
        weight * (1.0 + cfg.same_media_followup_weight * math.log1p(count - 1))
        for weight, count in by_media.values()
    )
    span_mult = 1.0 + cfg.sustained_day_bonus * math.log1p(max(0, len(days) - 1))
    return base * span_mult


def media_log_signal(media_sources: Iterable[Source], cfg: MediaCoverageParams) -> float:
    raw = math.log1p(media_coverage_score(media_sources, cfg)) - math.log1p(cfg.reference_score)
    return min(cfg.max_log_ratio, max(cfg.min_log_ratio, raw))


SOFT_CAP_CEILING = 0.96
SOFT_CAP_POWER = 4.0


def soft_cap(
    value: float,
    ceiling: float = SOFT_CAP_CEILING,
    power: float = SOFT_CAP_POWER,
) -> float:
    if value <= 0.0:
        return 0.0
    return float(ceiling * value / ((ceiling**power + value**power) ** (1.0 / power)))


class EventEvidence(NamedTuple):
    potential: float
    log_doubt: float
    media_signal: float

    def strength(self, elasticity: float) -> float:
        support = -math.expm1(self.log_doubt * math.exp(elasticity * self.media_signal))
        return soft_cap(self.potential * support)


def event_evidence(event: ActiveEvent, storage: Storage, params: Parameters) -> EventEvidence:
    vs = volume_scale(event.involved_volume_kg, event.volume_tier, event.supply_chain_level)
    potential = (
        params.severity_base[event.hazard_severity]
        * params.storages[storage].hazard_align_multiplier
        * float(max(vs, vs**params.small_volume_exp))
    )
    log_doubt = math.log1p(-event.confidence) if event.confidence < 1.0 else -math.inf
    return EventEvidence(
        potential, log_doubt, media_log_signal(event.media_sources, params.media_coverage)
    )
