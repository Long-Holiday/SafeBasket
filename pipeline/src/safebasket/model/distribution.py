from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

from safebasket.contracts.event import ActiveEvent, DistributionPlan


@dataclass(frozen=True)
class ReleaseFlow:
    event: ActiveEvent
    fraction: float
    stage: int


def release_flows(event: ActiveEvent, as_of: date) -> Iterator[ReleaseFlow]:
    if event.confirmed_no_distribution:
        return
    plan = event.distribution_plan
    if plan is None:
        yield ReleaseFlow(event, 1.0, 0)
        return
    if not any(s.url == plan.source_url and s.published_at <= as_of for s in event.media_sources):
        yield ReleaseFlow(event.model_copy(update={"distribution_plan": None}), 1.0, 0)
        return
    current, remaining = event, 1.0
    for index, stage in enumerate(plan.stages):
        converted = remaining * stage.fraction
        if remaining > converted:
            yield ReleaseFlow(current, remaining - converted, index)
        remaining = converted
        current = event.model_copy(
            update={
                "origin_location": stage.location,
                "foods": [stage.output],
                "incident_date": stage.release.first,
                "supply_chain_level": stage.level,
                "explicit_destinations": stage.destinations,
                "distribution_plan": DistributionPlan(
                    source_url=plan.source_url, release=stage.release
                ),
                "destination_control_sources": {},
                "is_seized_or_recalled": False,
                "exposure_or_seizure_date": None,
            }
        )
    yield ReleaseFlow(current, remaining, len(plan.stages))
