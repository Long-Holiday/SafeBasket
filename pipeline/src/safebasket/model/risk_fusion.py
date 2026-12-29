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
    CategoryCalibration,
    SeasonalHarmonic,
)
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


def seasonal_factor(day: date, harmonic: SeasonalHarmonic) -> float:
    omega = 2.0 * math.pi * day.timetuple().tm_yday / 365.25
    return math.exp(harmonic.sin1 * math.sin(omega) + harmonic.cos1 * math.cos(omega))


def beta_calibrate(prob: Vector | float, params: BetaCalibratorParams) -> Vector:
    p = np.clip(np.asarray(prob, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    logit = params.c + params.a * np.log(p) - params.b * np.log1p(-p)
    return np.asarray(expit(logit), dtype=np.float64)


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


def lookup_baseline(adcode: str, cat_cal: CategoryCalibration) -> BaselinePosterior:
    post = cat_cal.city_baselines.get(adcode) or cat_cal.province_baselines.get(adcode[:2])
    if post is not None:
        return post
    rate = min(0.99, max(1e-4, cat_cal.national_rate))
    strength = cat_cal.province_strength
    return BaselinePosterior(alpha=rate * strength, beta=(1.0 - rate) * strength)


def _calibrate_series(
    adcode: str, today: date, event_hazard_today: float, cat_cal: CategoryCalibration
) -> tuple[float, float, tuple[float, float], float]:
    post = lookup_baseline(adcode, cat_cal)
    s_fac = seasonal_factor(today, cat_cal.seasonal)

    def combine(base_prob: float) -> float:
        adj = min(0.99, max(1e-6, base_prob * s_fac))
        h0 = -math.log1p(-adj)
        return float(beta_calibrate(-math.expm1(-(h0 + event_hazard_today)), cat_cal.beta_map))

    base_adj = min(0.99, max(1e-6, post.mean * s_fac))
    baseline_prob = float(beta_calibrate(base_adj, cat_cal.beta_map))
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
    food: Food,
    label: str,
    traces: dict[str, Trace],
    adcode: str | None = None,
    today: date | None = None,
    cat_cal: CategoryCalibration | None = None,
) -> Series:
    values = np.asarray([i.values for i in impacts], dtype=np.float64).reshape(-1, 29)
    raw, shares = fuse(values)
    scaled_hazard_today = 0.0
    if cat_cal is not None:
        h_ev = -np.log1p(-values).sum(axis=0)
        h_scaled = cat_cal.event_hazard_scale * np.power(
            np.maximum(0.0, h_ev), cat_cal.event_hazard_power
        )
        raw = -100 * np.expm1(-h_scaled)
        scaled_hazard_today = float(h_scaled[TODAY])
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
    calibrated_fail_prob: float | None = None
    baseline_fail_prob: float | None = None
    fail_prob_ci90: tuple[float, float] | None = None
    risk_ratio: float | None = None
    if cat_cal is not None and adcode is not None and today is not None:
        calibrated_fail_prob, baseline_fail_prob, fail_prob_ci90, risk_ratio = _calibrate_series(
            adcode, today, scaled_hazard_today, cat_cal
        )
    return Series(
        label=label,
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
        edges: list[Edge],
        params: Parameters,
        today: date,
        calibration: CalibrationArtifact | None = None,
    ):
        self.network = Network(cities, edges, params, calibration)
        self.today = today
        self.calibration = calibration

    def impacts(self, event: ActiveEvent) -> Iterator[tuple[str, Food, Impact]]:
        if event.confirmed_no_distribution:
            return
        for food in event.food_categories:
            spread = self.network.spread_with_variance(event, food)
            routes = [item.propagation for item in spread.values()]
            variances = [item.transit_variance for item in spread.values()]
            cat_cal = self.calibration.categories[food] if self.calibration else None
            values = impulse(
                event,
                food,
                routes,
                self.network.params,
                self.today,
                transit_variances=variances,
                shelf_scale=cat_cal.shelf_scale if cat_cal else 1.0,
                seizure_scale=cat_cal.seizure_scale if cat_cal else 1.0,
            )
            for (code, item), row in zip(spread.items(), values, strict=True):
                yield code, food, Impact(event, item.propagation, row)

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
                    impacts[code, food],
                    food,
                    self.network.params.categories[food].label,
                    traces,
                    adcode=code,
                    today=self.today,
                    cat_cal=self.calibration.categories[food] if self.calibration else None,
                )
                for food in FOODS
            }
            yield city, series, traces
