from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

import numpy as np

from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.output import TODAY, Contribution, Propagation, Resonance, Series, Trace
from safebasket.contracts.reference import FOODS, City, Edge, Food, Parameters

from .graph_diffusion import Network
from .impulse_curve import Vector, impulse


@dataclass
class Impact:
    event: ActiveEvent
    propagation: Propagation
    values: Vector


def fuse(values: Vector) -> tuple[Vector, Vector]:
    hazard = -np.log1p(-values)
    total = hazard.sum(axis=0)
    shares = np.divide(hazard, total, out=np.zeros_like(hazard), where=total > 0)
    return -100 * np.expm1(-total), shares


def percentages(shares: Vector) -> list[int]:
    raw = shares * 100
    whole = np.floor(raw).astype(int)
    remainder = 100 - int(whole.sum())
    whole[np.argsort(whole - raw, kind="stable")[:remainder]] += 1
    return [int(i) for i in whole]


def explain(impact: Impact, day: int, share: int) -> Contribution:
    e, route = impact.event, impact.propagation
    relation = {
        "explicit_destination": "报道点名流向",
        "inferred": "模型推测，非确认流向",
        "local": "本地事件",
    }[route.relation]
    reason = f"{e.origin_location.city} {e.supply_chain_level}，{relation}"
    if route.estimated_transit_days:
        reason += f"，估算运输 {route.estimated_transit_days:.1f} 天"
    if e.is_seized_or_recalled:
        reason += f"，{e.exposure_or_seizure_date} 查封或召回"
    return Contribution(
        event_id=e.event_id,
        contribution_score=round(float(100 * impact.values[day])),
        share_pct=share,
        reason=reason,
    )


def trace(impact: Impact, food: Food) -> Trace:
    e = impact.event
    sources = sorted(e.media_sources, key=lambda m: (-m.weight, m.url))
    return Trace(
        title=e.title_concise,
        origin_adcode=e.origin_location.adcode,
        origin_city=e.origin_location.city,
        supply_chain_level=e.supply_chain_level,
        hazard_severity=e.hazard_severity,
        incident_date=e.incident_date,
        seizure_date=e.exposure_or_seizure_date if e.is_seized_or_recalled else None,
        is_seized=e.is_seized_or_recalled,
        propagation=impact.propagation,
        propagation_by_category={food: impact.propagation},
        media_resonance=Resonance(
            article_count=len(sources), weighted_score=e.weighted_score, top_sources=sources[:3]
        ),
        plain_summary=e.plain_summary_for_elderly,
    )


def series_for(impacts: list[Impact], food: Food, label: str, traces: dict[str, Trace]) -> Series:
    values = np.asarray([i.values for i in impacts], dtype=np.float64).reshape(-1, 29)
    raw, shares = fuse(values)
    scores = [round(float(x)) for x in raw]
    points: dict[int, list[Contribution]] = {}
    for i, score in enumerate(scores):
        if score < 10:
            continue
        if 0 < i < TODAY and (score - scores[i - 1]) * (scores[i + 1] - score) >= 0:
            continue
        breakdown = []
        for impact, share in zip(impacts, percentages(shares[:, i]), strict=True):
            if not share:
                continue
            event_id = impact.event.event_id
            if event_id not in traces:
                traces[event_id] = trace(impact, food)
            traces[event_id].propagation_by_category[food] = impact.propagation
            breakdown.append(explain(impact, i, share))
        points[i] = sorted(breakdown, key=lambda p: -p.share_pct)
    delta = scores[TODAY + 7] - scores[TODAY]
    return Series(
        label=label,
        today_score=scores[TODAY],
        scores=scores,
        trend_7d="rising" if delta >= 5 else "falling" if delta <= -5 else "stable",
        point_explanations=points,
    )


class Forecast:
    def __init__(self, cities: dict[str, City], edges: list[Edge], params: Parameters, today: date):
        self.network = Network(cities, edges, params)
        self.today = today

    def impacts(self, event: ActiveEvent) -> Iterator[tuple[str, Food, Impact]]:
        if event.confirmed_no_distribution:
            return
        for food in event.food_categories:
            routes = self.network.spread(event, food)
            values = impulse(event, food, list(routes.values()), self.network.params, self.today)
            for (code, route), row in zip(routes.items(), values, strict=True):
                yield code, food, Impact(event, route, row)

    def significant_today(self, event: ActiveEvent) -> bool:
        return any(i.values[TODAY] >= 0.01 for _, _, i in self.impacts(event))

    def compute(
        self, events: list[ActiveEvent]
    ) -> Iterator[tuple[City, dict[Food, Series], dict[str, Trace]]]:
        impacts: dict[tuple[str, Food], list[Impact]] = defaultdict(list)
        for event in sorted(events, key=lambda e: e.event_id):
            for code, food, impact in self.impacts(event):
                if impact.values.max() > 0:
                    impacts[code, food].append(impact)
        for code, city in self.network.cities.items():
            traces: dict[str, Trace] = {}
            series = {
                food: series_for(
                    impacts[code, food], food, self.network.params.categories[food].label, traces
                )
                for food in FOODS
            }
            yield city, series, traces
