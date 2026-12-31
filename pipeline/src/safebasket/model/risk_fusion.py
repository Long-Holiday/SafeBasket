from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

import numpy as np

from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.freight import Freight
from safebasket.contracts.output import (
    TODAY,
    Contribution,
    EventBrief,
    Exposure,
    Propagation,
    Series,
    Trace,
)
from safebasket.contracts.reference import NATION, City, Parameters, Storage

from .distribution import ReleaseFlow, release_flows
from .evidence import as_of_events
from .graph_diffusion import Network
from .impulse_curve import EventSignal, Vector, event_signal

EXPLANATION_SCORE_FLOOR = 5


@dataclass
class Impact:
    event: ActiveEvent
    propagation: Propagation
    signal: EventSignal
    flow: ReleaseFlow | None = None

    @property
    def values(self) -> Vector:
        return self.signal.values

    @property
    def released(self) -> ActiveEvent:
        return self.flow.event if self.flow else self.event

    @property
    def exposure(self) -> Exposure:
        plan = self.released.distribution_plan
        return Exposure(
            **dict(self.propagation),
            control_date=self.released.control_date(self.propagation.target_adcode),
            release=plan.release if plan else None,
            processing_stage=self.flow.stage if self.flow else 0,
        )


def fuse(
    values: Vector, *, inferred: list[bool] | None = None, diffusion_exponent: float = 1.0
) -> tuple[Vector, Vector]:
    hazard = -np.log1p(-values)
    if inferred and sum(inferred) > 1 and diffusion_exponent < 1.0:
        modeled = hazard[inferred]
        peak = modeled.max(axis=0)
        relative = np.divide(modeled, peak, out=np.zeros_like(modeled), where=peak > 0)
        weights = relative ** (1.0 / diffusion_exponent)
        mass = np.maximum(1.0, weights.sum(axis=0))
        hazard[inferred] = peak * weights / mass ** (1.0 - diffusion_exponent)
    total = hazard.sum(axis=0)
    shares = np.divide(hazard, total, out=np.zeros_like(hazard), where=total > 0)
    return -100 * np.expm1(-total), shares


def percentages(shares: Vector) -> list[int]:
    raw = shares * 100
    whole = np.floor(raw).astype(int)
    remainder = 100 - int(whole.sum())
    whole[np.argsort(whole - raw, kind="stable")[:remainder]] += 1
    return [int(i) for i in whole]


def explain(impact: Impact, day: int, share: int, pooled: bool = False) -> Contribution:
    e, route = impact.released, impact.exposure
    relation = {
        "explicit_destination": "报道点名流向",
        "inferred": (
            "全国影响，非确认本地流向" if e.origin_location == NATION else "模型推测，非确认流向"
        ),
        "local": "本地事件",
    }[route.relation]
    reason = f"{e.origin_location.city} {e.supply_chain_level}，{relation}"
    if pooled and route.relation == "inferred":
        reason += "，多条推测流向合并折减"
    if e.involved_volume_kg is None:
        reason += "，涉案量不明"
    if route.processing_stage:
        reason = f"第{route.processing_stage}次加工后，{reason}"
    if route.release:
        reason += f"，{route.release.first} 至 {route.release.last} 出货"
    if route.estimated_transit_days:
        reason += f"，估算运输 {route.estimated_transit_days:.1f} 天"
    if route.relation == "explicit_destination":
        reason += (
            f"，{route.control_date} 报道当地处置" if route.control_date else "，缺少当地处置确认"
        )
    elif route.control_date:
        reason += f"，{route.control_date} 查封或召回"
    mostly_residual = bool(impact.signal.unresolved[day] > impact.signal.physical[day])
    if mostly_residual:
        reason += "，主要为事件残余信号，不代表该批次仍在售"
    return Contribution(
        event_id=e.event_id,
        contribution_score=round(float(100 * impact.values[day])),
        share_pct=share,
        mostly_residual=mostly_residual,
        reason=reason,
    )


def trace(impact: Impact, food: str) -> Trace:
    return Trace(
        **dict(EventBrief.of(impact.event)),
        propagation=impact.propagation,
        propagation_by_food={food: impact.exposure},
    )


def series_for(
    impacts: list[Impact],
    food: str,
    traces: dict[str, Trace],
    diffusion_exponent: float = 1.0,
) -> Series:
    values = np.asarray([i.values for i in impacts], dtype=np.float64).reshape(-1, 29)
    inferred = [i.propagation.relation == "inferred" for i in impacts]
    raw, shares = fuse(values, inferred=inferred, diffusion_exponent=diffusion_exponent)
    scores = [round(float(x)) for x in raw]
    points: dict[int, list[Contribution]] = {}
    for i, score in enumerate(scores):
        if score < EXPLANATION_SCORE_FLOOR:
            continue
        if 0 < i < TODAY and (score - scores[i - 1]) * (scores[i + 1] - score) >= 0:
            continue
        pooled = diffusion_exponent < 1.0 and bool(np.count_nonzero(values[inferred, i]) > 1)
        breakdown = []
        for impact, share in zip(impacts, percentages(shares[:, i]), strict=True):
            if not share:
                continue
            event_id = impact.event.event_id
            if event_id not in traces:
                traces[event_id] = trace(impact, food)
            traces[event_id].propagation_by_food[food] = impact.exposure
            breakdown.append(explain(impact, i, share, pooled))
        points[i] = sorted(breakdown, key=lambda p: -p.share_pct)
    delta = scores[TODAY + 7] - scores[TODAY]
    return Series(
        today_score=scores[TODAY],
        scores=scores,
        trend_7d="rising" if delta >= 5 else "falling" if delta <= -5 else "stable",
        point_explanations=points,
    )


class Forecast:
    def __init__(self, cities: dict[str, City], freight: Freight, params: Parameters, today: date):
        self.network = Network(cities, freight, params)
        self.today = today

    def impacts(self, event: ActiveEvent) -> Iterator[tuple[str, Storage, Impact]]:
        yield from self._impacts([event])

    def _impacts(self, events: list[ActiveEvent]) -> Iterator[tuple[str, Storage, Impact]]:
        for event in sorted(as_of_events(events, self.today), key=lambda e: e.event_id):
            for flow in release_flows(event, self.today):
                yield from self._flow_impacts(event, flow)

    def _flow_impacts(
        self, source: ActiveEvent, flow: ReleaseFlow
    ) -> Iterator[tuple[str, Storage, Impact]]:
        event = flow.event
        for storage in sorted(event.storages):
            spread = self.network.spread_with_variance(event, storage)
            routes = [item.propagation for item in spread.values()]
            variances = [item.transit_variance for item in spread.values()]
            signal = event_signal(
                event, storage, routes, self.network.params, self.today, variances
            )
            for index, (code, item) in enumerate(spread.items()):
                yield (
                    code,
                    storage,
                    Impact(
                        source,
                        item.propagation,
                        EventSignal(
                            signal.physical[index] * flow.fraction,
                            signal.unresolved[index] * flow.fraction,
                        ),
                        flow,
                    ),
                )

    def significant_today(self, event: ActiveEvent) -> bool:
        return any(i.values[TODAY] >= 0.01 for _, _, i in self.impacts(event))

    def compute(
        self, events: list[ActiveEvent]
    ) -> Iterator[tuple[City, dict[str, Series], dict[str, Trace]]]:
        impacts: dict[str, dict[str, list[Impact]]] = defaultdict(lambda: defaultdict(list))
        for code, storage, impact in self._impacts(events):
            if impact.values.max() <= 0:
                continue
            for food in impact.released.foods:
                if food.storage == storage:
                    impacts[code][food.name].append(impact)
        for code, city in self.network.cities.items():
            traces: dict[str, Trace] = {}
            series = {
                food: series_for(
                    items,
                    food,
                    traces,
                    diffusion_exponent=self.network.params.diffusion_exponent,
                )
                for food, items in impacts[code].items()
            }
            visible = {food: curve for food, curve in series.items() if any(curve.scores)}
            ranked = sorted(
                visible.items(),
                key=lambda item: (-item[1].today_score, -max(item[1].scores), item[0]),
            )
            yield city, dict(ranked), traces
