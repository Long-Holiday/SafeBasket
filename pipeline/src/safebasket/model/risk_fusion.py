import math
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

import numpy as np
from scipy.special import betaincinv, expit

from safebasket.contracts.calibration import (
    BaselinePosterior,
    BetaCalibratorParams,
    CalibrationArtifact,
    SeasonalHarmonic,
    StorageCalibration,
)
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
from .impulse_curve import EventSignal, Vector, event_signal, impulse

EXPLANATION_SCORE_FLOOR = 5


@dataclass
class Impact:
    event: ActiveEvent
    propagation: Propagation
    signal: EventSignal
    inspection_today: float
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


def seasonal_factor(day: date, harmonic: SeasonalHarmonic) -> float:
    omega = 2.0 * math.pi * day.timetuple().tm_yday / 365.25
    return math.exp(harmonic.sin1 * math.sin(omega) + harmonic.cos1 * math.cos(omega))


def beta_calibrate(prob: Vector | float, params: BetaCalibratorParams) -> Vector:
    p = np.clip(np.asarray(prob, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    logit = params.c + params.a * np.log(p) - params.b * np.log1p(-p)
    return np.asarray(expit(logit), dtype=np.float64)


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


def lookup_baseline(adcode: str, fitted: StorageCalibration) -> BaselinePosterior:
    post = fitted.city_baselines.get(adcode) or fitted.province_baselines.get(adcode[:2])
    if post is not None:
        return post
    rate = min(0.99, max(1e-4, fitted.national_rate))
    strength = fitted.province_strength
    return BaselinePosterior(alpha=rate * strength, beta=(1.0 - rate) * strength)


def _calibrate_series(
    adcode: str, today: date, event_hazard_today: float, fitted: StorageCalibration
) -> tuple[float, float, tuple[float, float], float]:
    post = lookup_baseline(adcode, fitted)
    s_fac = seasonal_factor(today, fitted.seasonal)

    def combine(base_prob: float) -> float:
        adj = min(0.99, max(1e-6, base_prob * s_fac))
        h0 = -math.log1p(-adj)
        return float(beta_calibrate(-math.expm1(-(h0 + event_hazard_today)), fitted.beta_map))

    base_adj = min(0.99, max(1e-6, post.mean * s_fac))
    baseline_prob = float(beta_calibrate(base_adj, fitted.beta_map))
    cal_prob = combine(post.mean)
    lo_base = float(betaincinv(post.alpha, post.beta, 0.05))
    hi_base = float(betaincinv(post.alpha, post.beta, 0.95))
    ci_lo = combine(lo_base)
    ci_hi = max(ci_lo, combine(hi_base))
    ratio = round(cal_prob / max(baseline_prob, 1e-6), 3)
    return (
        min(1.0, max(0.0, cal_prob)),
        min(1.0, max(0.0, baseline_prob)),
        (min(1.0, max(0.0, ci_lo)), min(1.0, max(0.0, ci_hi))),
        ratio,
    )


def series_for(
    impacts: list[Impact],
    food: str,
    traces: dict[str, Trace],
    adcode: str | None = None,
    today: date | None = None,
    fitted: StorageCalibration | None = None,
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
    calibrated_fail_prob: float | None = None
    baseline_fail_prob: float | None = None
    fail_prob_ci90: tuple[float, float] | None = None
    risk_ratio: float | None = None
    if (
        fitted is not None
        and (fitted.city_baselines or fitted.province_baselines)
        and adcode is not None
        and today is not None
    ):
        hazard_today = -math.fsum(math.log1p(-i.inspection_today) for i in impacts)
        scaled_hazard_today = fitted.event_hazard_scale * hazard_today**fitted.event_hazard_power
        calibrated_fail_prob, baseline_fail_prob, fail_prob_ci90, risk_ratio = _calibrate_series(
            adcode, today, scaled_hazard_today, fitted
        )
    return Series(
        today_score=scores[TODAY],
        scores=scores,
        trend_7d="rising" if delta >= 5 else "falling" if delta <= -5 else "stable",
        point_explanations=points,
        calibrated_fail_prob=calibrated_fail_prob,
        baseline_fail_prob=baseline_fail_prob,
        fail_prob_ci90=fail_prob_ci90,
        risk_ratio=risk_ratio,
    )


class Forecast:
    def __init__(
        self,
        cities: dict[str, City],
        freight: Freight,
        params: Parameters,
        today: date,
        calibration: CalibrationArtifact | None = None,
    ):
        self.network = Network(
            cities, freight, params, calibration.kernels if calibration else None
        )
        self.today = today
        self.calibration = calibration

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
            fitted = self.calibration.storages[storage] if self.calibration else None
            params = self.network.params
            signal = event_signal(event, storage, routes, params, self.today, variances)
            inspection = signal.physical[:, TODAY]
            if fitted and (
                fitted.shelf_scale != 1.0
                or fitted.seizure_scale != 1.0
                or fitted.media_hazard_weight != params.media_coverage.prior_elasticity
            ):
                inspection = impulse(
                    event,
                    storage,
                    routes,
                    params,
                    self.today,
                    variances,
                    shelf_scale=fitted.shelf_scale,
                    seizure_scale=fitted.seizure_scale,
                    media_elasticity=fitted.media_hazard_weight,
                    today_only=True,
                )[:, 0]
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
                        float(inspection[index] * flow.fraction),
                        flow,
                    ),
                )

    def significant_today(self, event: ActiveEvent) -> bool:
        return any(i.values[TODAY] >= 0.01 for _, _, i in self.impacts(event))

    def compute(
        self, events: list[ActiveEvent]
    ) -> Iterator[tuple[City, dict[str, Series], dict[str, Trace]]]:
        storages: dict[str, set[Storage]] = defaultdict(set)
        impacts: dict[str, dict[str, list[Impact]]] = defaultdict(lambda: defaultdict(list))
        for code, storage, impact in self._impacts(events):
            if impact.values.max() <= 0:
                continue
            for food in impact.released.foods:
                if food.storage == storage:
                    storages[food.name].add(storage)
                    impacts[code][food.name].append(impact)
        for code, city in self.network.cities.items():
            traces: dict[str, Trace] = {}
            series = {
                food: series_for(
                    items,
                    food,
                    traces,
                    adcode=code,
                    today=self.today,
                    diffusion_exponent=self.network.params.diffusion_exponent,
                    fitted=self.calibration.storages[next(iter(storages[food]))]
                    if self.calibration and len(storages[food]) == 1
                    else None,
                )
                for food, items in impacts[code].items()
            }
            visible = {food: curve for food, curve in series.items() if any(curve.scores)}
            ranked = sorted(
                visible.items(),
                key=lambda item: (-item[1].today_score, -max(item[1].scores), item[0]),
            )
            yield city, dict(ranked), traces
