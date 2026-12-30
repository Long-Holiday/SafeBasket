import math
from collections import defaultdict
from collections.abc import Iterable
from datetime import date

import numpy as np
from numpy.typing import NDArray
from scipy.special import gammainc, gammaincinv

from safebasket.contracts.event import ActiveEvent, Source, volume_scale
from safebasket.contracts.output import TODAY, Propagation
from safebasket.contracts.reference import MediaCoverageParams, Parameters, Storage

type Vector = NDArray[np.float64]

_GL_X, _GL_W = np.polynomial.legendre.leggauss(12)
_Q_NODES = 0.5 * (_GL_X + 1.0)
_Q_WEIGHTS = 0.5 * _GL_W

_P_X, _P_W = np.polynomial.legendre.leggauss(6)
_P_NODES = 0.5 * (_P_X + 1.0)
_P_WEIGHTS = 0.5 * _P_W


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


def _single_cohort_scalar(age: float, shape: float, mean: float, beta: float, lam: float) -> float:
    if age <= 0.0:
        return 0.0
    arrival = float(gammainc(shape, shape * age / mean))
    if arrival <= 0.0:
        return 0.0
    q_prob = np.clip(arrival * _Q_NODES, 0.0, 1.0 - 1e-15)
    u = np.minimum(age, (mean / shape) * gammaincinv(shape, q_prob))
    residence = np.maximum(0.0, age - u)
    survival = np.exp(-((residence / lam) ** beta))
    return arrival * float(np.sum(_Q_WEIGHTS * survival))


def _single_cohort_vec(age: Vector, shape: Vector, mean: Vector, beta: float, lam: float) -> Vector:
    pos_age = np.maximum(0.0, age)
    arrival = gammainc(shape, shape * pos_age / mean)
    q_prob = np.clip(arrival[..., None] * _Q_NODES, 0.0, 1.0 - 1e-15)
    u = np.minimum(
        pos_age[..., None], (mean / shape)[..., None] * gammaincinv(shape[..., None], q_prob)
    )
    residence = np.maximum(0.0, pos_age[..., None] - u)
    survival = np.exp(-((residence / lam) ** beta))
    return np.asarray(
        np.where(pos_age > 0.0, arrival * np.sum(_Q_WEIGHTS * survival, axis=-1), 0.0),
        dtype=np.float64,
    )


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
    if len(age) == 0:
        return np.zeros(0, dtype=np.float64)
    base_shape = np.minimum(5.0, 2.5 * np.sqrt(np.maximum(1.0, hops)))
    shape = np.clip((mean**2) / ((mean**2) / base_shape + np.maximum(0.0, var_path)), 1.5, 6.0)
    pos_age = np.maximum(0.0, age)
    arr0 = gammainc(shape, shape * pos_age / mean)
    qp0 = np.clip(arr0[..., None] * _Q_NODES, 0.0, 1.0 - 1e-15)
    u0 = np.minimum(
        pos_age[..., None], (mean / shape)[..., None] * gammaincinv(shape[..., None], qp0)
    )
    res0 = np.maximum(0.0, pos_age[..., None] - u0)
    surv0 = np.exp(-((res0 / lam[..., None]) ** beta[..., None]))
    p0 = np.where(pos_age > 0.0, arr0 * np.sum(_Q_WEIGHTS * surv0, axis=-1), 0.0)
    has_pre = (pre_exposure_days > 0.0) & (pre_exposure_gain > 0.0) & (age > -pre_exposure_days)
    if np.any(has_pre):
        idx = np.flatnonzero(has_pre)
        sh_age = age[idx, None] + pre_exposure_days[idx, None] * _P_NODES[None, :]
        pos_s = np.maximum(0.0, sh_age)
        sh_s = shape[idx, None]
        m_s = mean[idx, None]
        arr_s = gammainc(sh_s, sh_s * pos_s / m_s)
        qp_s = np.clip(arr_s[..., None] * _Q_NODES, 0.0, 1.0 - 1e-15)
        u_s = np.minimum(
            pos_s[..., None], (m_s / sh_s)[..., None] * gammaincinv(sh_s[..., None], qp_s)
        )
        res_s = np.maximum(0.0, pos_s[..., None] - u_s)
        surv_s = np.exp(-((res_s / lam[idx, None, None]) ** beta[idx, None, None]))
        pre_vals = np.where(pos_s > 0.0, arr_s * np.sum(_Q_WEIGHTS * surv_s, axis=-1), 0.0)
        pre_avg = np.sum(_P_WEIGHTS * pre_vals, axis=-1)
        psi = p0.copy()
        psi[idx] = 1.0 - (1.0 - p0[idx]) * np.exp(
            -pre_exposure_gain[idx] * np.log1p(pre_exposure_days[idx]) * pre_avg
        )
    else:
        psi = p0
    has_seiz = seizure_elapsed >= 0.0
    if np.any(has_seiz):
        mult = np.where(
            has_seiz,
            seizure_floor
            + (1.0 - seizure_floor)
            * np.exp2(-np.maximum(0.0, seizure_elapsed) / seizure_half_life),
            1.0,
        )
        psi = psi * mult
    return np.asarray(np.where(age > -pre_exposure_days, psi, 0.0), dtype=np.float64)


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
    if age <= -pre_exposure_days:
        return 0.0
    base_shape = min(5.0, 2.5 * math.sqrt(max(1, hops)))
    shape = min(6.0, max(1.5, (mean * mean) / ((mean * mean) / base_shape + max(0.0, var_path))))
    p0 = _single_cohort_scalar(age, shape, mean, beta, lam)
    if pre_exposure_days > 0.0 and pre_exposure_gain > 0.0:
        pre_avg = sum(
            float(wt)
            * _single_cohort_scalar(age + pre_exposure_days * float(node), shape, mean, beta, lam)
            for node, wt in zip(_P_NODES, _P_WEIGHTS, strict=True)
        )
        psi = 1.0 - (1.0 - p0) * math.exp(
            -pre_exposure_gain * math.log1p(pre_exposure_days) * pre_avg
        )
    else:
        psi = p0
    if seizure_elapsed is not None:
        psi *= seizure_floor + (1.0 - seizure_floor) * (
            2.0 ** (-seizure_elapsed / seizure_half_life)
        )
    return psi


def _arrival_params(
    event: ActiveEvent,
    routes: list[Propagation],
    params: Parameters,
    transit_variances: list[float] | None,
) -> tuple[Vector, Vector]:
    dt = np.array([p.estimated_transit_days for p in routes], dtype=np.float64)[:, None]
    hops = np.array([max(1, len(p.path_cities) - 1) for p in routes], dtype=np.float64)[:, None]
    var_path = (
        np.zeros((len(routes), 1), dtype=np.float64)
        if transit_variances is None
        else np.maximum(0.0, np.asarray(transit_variances, dtype=np.float64)[:, None])
    )
    mean = dt + params.supply_levels[event.supply_chain_level].dist_lag_days
    base_shape = np.minimum(5.0, 2.5 * np.sqrt(hops))
    shape = np.clip((mean**2) / ((mean**2) / base_shape + var_path), 1.5, 6.0)
    return mean, shape


def _control_decay(
    event: ActiveEvent, routes: list[Propagation], today: date, floor: float, half_life: float
) -> Vector:
    controls = [event.control_date(route.target_adcode) for route in routes]
    ages = np.array([(today - d).days if d else -np.inf for d in controls])
    elapsed = np.maximum(0.0, np.arange(-TODAY, TODAY + 1, dtype=np.float64) + ages[:, None])
    return np.asarray(floor + (1.0 - floor) * np.exp2(-elapsed / half_life), dtype=np.float64)


def unresolved_floor(
    event: ActiveEvent,
    storage: Storage,
    routes: list[Propagation],
    params: Parameters,
    today: date,
    transit_variances: list[float] | None = None,
    seizure_scale: float = 1.0,
) -> Vector:
    rule = params.persistence
    share = rule.severity_share[event.hazard_severity] * rule.level_share[event.supply_chain_level]
    if event.distribution_plan or share == 0.0:
        return np.zeros((len(routes), 2 * TODAY + 1), dtype=np.float64)
    age = np.maximum(
        0.0,
        np.arange(-TODAY, TODAY + 1, dtype=np.float64) + (today - event.release_start).days,
    )
    mean, shape = _arrival_params(event, routes, params, transit_variances)
    half_life = effective_seizure_half_life(event, storage, params, seizure_scale=seizure_scale)
    weights = np.array([p.transfer_weight for p in routes], dtype=np.float64)[:, None]
    return np.asarray(
        event_strength(event, storage, params)
        * weights
        * share
        * gammainc(shape, shape * age / mean)
        * np.exp2(-age / rule.half_life_days)
        * _control_decay(event, routes, today, rule.controlled_share, half_life),
        dtype=np.float64,
    )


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
) -> Vector:
    cfg = params.storages[storage]
    level = event.supply_chain_level
    days = event.distribution_plan.release.days if event.distribution_plan else 1
    age = (
        np.arange(-TODAY - days + 1, TODAY + 1, dtype=np.float64)
        + (today - event.release_start).days
    )
    weights = np.array([p.transfer_weight for p in routes], dtype=np.float64)[:, None]
    mean, shape = _arrival_params(event, routes, params, transit_variances)
    lam = cfg.weibull_scale_lambda_days * shelf_scale
    p0 = _single_cohort_vec(age[None, :], shape, mean, cfg.weibull_shape_beta, lam)
    if days > 1:
        p0 = np.lib.stride_tricks.sliding_window_view(p0, days, axis=1).mean(axis=-1)
    w_pre = pre_exposure_window(event, storage, params)
    pre_gain = params.pre_exposure_gain
    if w_pre > 0.0 and pre_gain > 0.0:
        shifted = age[None, :, None] + w_pre * _P_NODES[None, None, :]
        pre_vals = _single_cohort_vec(
            shifted, shape[..., None], mean[..., None], cfg.weibull_shape_beta, lam
        )
        pre_avg = np.sum(_P_WEIGHTS * pre_vals, axis=-1)
        psi = 1.0 - (1.0 - p0) * np.exp(-pre_gain * math.log1p(w_pre) * pre_avg)
    else:
        psi = p0
    if event.is_seized_or_recalled or event.destination_control_sources:
        floor = cfg.seizure_residual_floor[level]
        half_life = effective_seizure_half_life(event, storage, params, seizure_scale=seizure_scale)
        psi *= _control_decay(event, routes, today, floor, half_life)
    strength = event_strength(event, storage, params, media_elasticity=media_elasticity)
    return np.asarray(np.clip(strength * weights * psi, 0.0, SOFT_CAP_CEILING), dtype=np.float64)
