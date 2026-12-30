import math
from collections import defaultdict
from collections.abc import Iterable
from datetime import date
from typing import NamedTuple

import numpy as np
from numpy.typing import NDArray
from scipy.special import gammainc, gammaincinv

from safebasket.contracts.event import ActiveEvent, Source, volume_scale
from safebasket.contracts.output import TODAY, Propagation
from safebasket.contracts.reference import MediaCoverageParams, Parameters, Storage

type Vector = NDArray[np.float64]

_GL_X, _GL_W = np.polynomial.legendre.leggauss(12)
_Q_TAIL = 0.5 * (1.0 - _GL_X)
_Q_NODES = 1.0 - _Q_TAIL**2
_Q_WEIGHTS = _GL_W * _Q_TAIL

_P_X, _P_W = np.polynomial.legendre.leggauss(6)
_P_NODES = 0.5 * (_P_X + 1.0)
_P_WEIGHTS = 0.5 * _P_W
_OFFSETS = np.arange(-TODAY, TODAY + 1, dtype=np.float64)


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


def effective_seizure_half_life(
    event: ActiveEvent,
    storage: Storage,
    params: Parameters,
    seizure_scale: float = 1.0,
) -> float:
    vs = volume_scale(event.involved_volume_kg, event.volume_tier, event.supply_chain_level)
    vol_mult = min(1.35, max(0.85, (vs / 0.55) ** params.seizure_volume_exp))
    base = params.storages[storage].seizure_half_life_days[event.supply_chain_level]
    return float(base * vol_mult * seizure_scale)


def pre_exposure_window(event: ActiveEvent, storage: Storage, params: Parameters) -> float:
    if event.distribution_plan:
        return 0.0
    base = params.supply_levels[event.supply_chain_level].pre_exposure_days
    if base <= 0.0:
        return 0.0
    vs = volume_scale(event.involved_volume_kg, event.volume_tier, event.supply_chain_level)
    vol_mult = min(1.5, max(0.75, (vs / 0.55) ** params.pre_exposure_volume_exp))
    lam = params.storages[storage].weibull_scale_lambda_days
    return float(min(10.0, 0.75 * lam, base * vol_mult))


def event_base_strength(event: ActiveEvent, storage: Storage, params: Parameters) -> float:
    vs = volume_scale(event.involved_volume_kg, event.volume_tier, event.supply_chain_level)
    return (
        params.severity_base[event.hazard_severity]
        * params.storages[storage].hazard_align_multiplier
        * float(max(vs, vs**params.small_volume_exp))
        * event.confidence
    )


def event_strength(
    event: ActiveEvent,
    storage: Storage,
    params: Parameters,
    media_elasticity: float | None = None,
) -> float:
    elasticity = (
        params.media_coverage.prior_elasticity if media_elasticity is None else media_elasticity
    )
    media_mult = math.exp(elasticity * media_log_signal(event.media_sources, params.media_coverage))
    return soft_cap(event_base_strength(event, storage, params) * media_mult)


class MarketState(NamedTuple):
    arrived: Vector
    active: Vector


class EventSignal(NamedTuple):
    physical: Vector
    unresolved: Vector

    @property
    def values(self) -> Vector:
        return self.physical + self.unresolved


def _cohort(age: Vector, shape: Vector, mean: Vector, beta: Vector, lam: Vector) -> MarketState:
    age = np.maximum(0.0, age)
    arrived = gammainc(shape, shape * age / mean)
    quantiles = arrived[..., None] * _Q_NODES
    transit = (mean / shape)[..., None] * gammaincinv(shape[..., None], quantiles)
    residence = np.maximum(0.0, age[..., None] - transit)
    survival = np.exp(-((residence / lam[..., None]) ** beta[..., None]))
    active = arrived * np.minimum(1.0, np.sum(_Q_WEIGHTS * survival, axis=-1))
    return MarketState(arrived, active)


def _renewal(
    age: Vector,
    mean: Vector,
    var_path: Vector,
    hops: Vector,
    beta: Vector,
    lam: Vector,
    window: Vector,
    gain: Vector,
) -> MarketState:
    base_shape = np.minimum(5.0, 2.5 * np.sqrt(np.maximum(1.0, hops)))
    shape = np.clip(mean**2 / (mean**2 / base_shape + np.maximum(0.0, var_path)), 1.5, 6.0)
    main = _cohort(age, shape, mean, beta, lam)
    if not np.any((window > 0) & (gain > 0)):
        return main
    earlier = _cohort(
        age[..., None] + window[..., None] * _P_NODES,
        shape[..., None],
        mean[..., None],
        beta[..., None],
        lam[..., None],
    )
    intensity = gain * np.log1p(window)

    def combine(current: Vector, previous: Vector) -> Vector:
        extra = -np.expm1(-intensity * np.sum(_P_WEIGHTS * previous, axis=-1))
        return np.asarray(current + (1.0 - current) * extra, dtype=np.float64)

    return MarketState(combine(main.arrived, earlier.arrived), combine(main.active, earlier.active))


def renewal_psi_batch(
    age: Vector,
    mean: Vector,
    var_path: Vector,
    hops: Vector,
    beta: Vector,
    lam: Vector,
    pre_exposure_days: Vector,
    pre_exposure_gain: Vector,
    seizure_elapsed: Vector,
    seizure_floor: Vector,
    seizure_half_life: Vector,
) -> Vector:
    state = _renewal(age, mean, var_path, hops, beta, lam, pre_exposure_days, pre_exposure_gain)
    decay = np.exp2(-np.maximum(0.0, seizure_elapsed) / seizure_half_life)
    return np.asarray(state.active * (seizure_floor + (1.0 - seizure_floor) * decay))


def renewal_psi_scalar(
    age: float,
    mean: float,
    var_path: float,
    hops: int,
    beta: float,
    lam: float,
    seizure_elapsed: float | None = None,
    seizure_floor: float = 0.0,
    seizure_half_life: float = 1.0,
    pre_exposure_days: float = 0.0,
    pre_exposure_gain: float = 0.0,
) -> float:
    values = (
        age,
        mean,
        var_path,
        hops,
        beta,
        lam,
        pre_exposure_days,
        pre_exposure_gain,
        seizure_elapsed or 0.0,
        seizure_floor,
        seizure_half_life,
    )
    return float(renewal_psi_batch(*(np.array([v], dtype=np.float64) for v in values))[0])


def _market_state(
    event: ActiveEvent,
    storage: Storage,
    routes: list[Propagation],
    params: Parameters,
    today: date,
    transit_variances: list[float] | None,
    radius: int = TODAY,
    shelf_scale: float = 1.0,
    seizure_scale: float = 1.0,
    media_elasticity: float | None = None,
) -> tuple[MarketState, Vector]:
    cfg = params.storages[storage]
    days = event.distribution_plan.release.days if event.distribution_plan else 1
    offsets = np.arange(-radius - days + 1, radius + 1, dtype=np.float64)
    age = offsets + (today - event.release_start).days
    dt = np.array([p.estimated_transit_days for p in routes], dtype=np.float64)[:, None]
    mean = dt + params.supply_levels[event.supply_chain_level].dist_lag_days
    hops = np.array([1.0 + p.redistribution_share for p in routes], dtype=np.float64)[:, None]
    variance = (
        np.zeros_like(mean)
        if transit_variances is None
        else np.asarray(transit_variances, dtype=np.float64)[:, None]
    )
    state = _renewal(
        age,
        mean,
        variance,
        hops,
        np.asarray(cfg.weibull_shape_beta),
        np.asarray(cfg.weibull_scale_lambda_days * shelf_scale),
        np.asarray(pre_exposure_window(event, storage, params)),
        np.asarray(params.pre_exposure_gain),
    )
    if days > 1:

        def average(values: Vector) -> Vector:
            return np.lib.stride_tricks.sliding_window_view(values, days, axis=1).mean(axis=-1)

        state = MarketState(average(state.arrived), average(state.active))
    decay = np.asarray(1.0)
    if event.is_seized_or_recalled or event.destination_control_sources:
        controls = [event.control_date(route.target_adcode) for route in routes]
        ages = np.array([(today - d).days if d else -np.inf for d in controls])
        elapsed = np.maximum(0.0, offsets[days - 1 :] + ages[:, None])
        half_life = effective_seizure_half_life(event, storage, params, seizure_scale)
        decay = np.exp2(-elapsed / half_life)
    floor = cfg.seizure_residual_floor[event.supply_chain_level]
    weights = np.array([p.transfer_weight for p in routes], dtype=np.float64)[:, None]
    scale = weights * event_strength(event, storage, params, media_elasticity)
    physical = scale * state.active * (floor + (1.0 - floor) * decay)
    return MarketState(scale * state.arrived, physical), decay


def event_signal(
    event: ActiveEvent,
    storage: Storage,
    routes: list[Propagation],
    params: Parameters,
    today: date,
    transit_variances: list[float] | None = None,
) -> EventSignal:
    state, decay = _market_state(event, storage, routes, params, today, transit_variances)
    rule = params.persistence
    share = rule.severity_share[event.hazard_severity] * rule.level_share[event.supply_chain_level]
    if event.distribution_plan or share == 0.0:
        return EventSignal(state.active, np.zeros_like(state.active))
    age = np.maximum(0.0, _OFFSETS + (today - event.release_start).days)
    control = rule.controlled_share + (1.0 - rule.controlled_share) * decay
    memory = np.asarray(share * control * np.exp2(-age / rule.half_life_days), dtype=np.float64)
    return EventSignal(state.active, (state.arrived - state.active) * memory)


def impulse(
    event: ActiveEvent,
    storage: Storage,
    routes: list[Propagation],
    params: Parameters,
    today: date,
    transit_variances: list[float] | None = None,
    shelf_scale: float = 1.0,
    seizure_scale: float = 1.0,
    media_elasticity: float | None = None,
    *,
    today_only: bool = False,
) -> Vector:
    state, _ = _market_state(
        event,
        storage,
        routes,
        params,
        today,
        transit_variances,
        radius=0 if today_only else TODAY,
        shelf_scale=shelf_scale,
        seizure_scale=seizure_scale,
        media_elasticity=media_elasticity,
    )
    return state.active
