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


def soft_cap(value: float, ceiling: float = 0.96, power: float = 3.0) -> float:
    if value <= 0.0:
        return 0.0
    return float(ceiling * value / ((ceiling**power + value**power) ** (1.0 / power)))


def event_base_strength(event: ActiveEvent, storage: Storage, params: Parameters) -> float:
    return (
        params.severity_base[event.hazard_severity]
        * params.storages[storage].hazard_align_multiplier
        * volume_scale(event.involved_volume_kg, event.volume_tier)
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
    return soft_cap(event_base_strength(event, storage, params) * media_mult, ceiling=0.96)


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
) -> float:
    if age <= 0.0:
        return 0.0
    base_shape = min(5.0, 2.5 * math.sqrt(max(1, hops)))
    shape = min(6.0, max(1.5, (mean * mean) / ((mean * mean) / base_shape + max(0.0, var_path))))
    arrival = float(gammainc(shape, shape * age / mean))
    if arrival <= 0.0:
        return 0.0
    q_prob = np.clip(arrival * _Q_NODES, 0.0, 1.0 - 1e-15)
    u = np.minimum(age, (mean / shape) * gammaincinv(shape, q_prob))
    residence = np.maximum(0.0, age - u)
    survival = np.exp(-((residence / lam) ** beta))
    psi = arrival * float(np.sum(_Q_WEIGHTS * survival))
    if seizure_elapsed is not None:
        psi *= seizure_floor + (1.0 - seizure_floor) * (
            2.0 ** (-seizure_elapsed / seizure_half_life)
        )
    return psi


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
    offsets = np.arange(-TODAY, TODAY + 1, dtype=np.float64)
    age = offsets + (today - event.incident_date).days
    dt = np.array([p.estimated_transit_days for p in routes], dtype=np.float64)[:, None]
    weights = np.array([p.transfer_weight for p in routes], dtype=np.float64)[:, None]
    hops = np.array([max(1, len(p.path_cities) - 1) for p in routes], dtype=np.float64)[:, None]
    var_path = (
        np.zeros((len(routes), 1), dtype=np.float64)
        if transit_variances is None
        else np.maximum(0.0, np.asarray(transit_variances, dtype=np.float64)[:, None])
    )
    mean = dt + params.supply_levels[level].dist_lag_days
    base_shape = np.minimum(5.0, 2.5 * np.sqrt(hops))
    shape = np.clip((mean**2) / ((mean**2) / base_shape + var_path), 1.5, 6.0)
    pos_age = np.maximum(0.0, age)[None, :]
    arrival = gammainc(shape, shape * pos_age / mean)
    q_prob = np.clip(arrival[..., None] * _Q_NODES, 0.0, 1.0 - 1e-15)
    u = np.minimum(
        pos_age[..., None], (mean / shape)[..., None] * gammaincinv(shape[..., None], q_prob)
    )
    residence = np.maximum(0.0, pos_age[..., None] - u)
    lam = cfg.weibull_scale_lambda_days * shelf_scale
    survival = np.exp(-((residence / lam) ** cfg.weibull_shape_beta))
    psi = np.where(pos_age > 0.0, arrival * np.sum(_Q_WEIGHTS * survival, axis=-1), 0.0)
    if event.is_seized_or_recalled and event.exposure_or_seizure_date:
        elapsed = np.maximum(0.0, offsets + (today - event.exposure_or_seizure_date).days)
        floor = cfg.seizure_residual_floor[level]
        half_life = cfg.seizure_half_life_days[level] * seizure_scale
        psi *= floor + (1.0 - floor) * np.exp2(-elapsed / half_life)
    strength = event_strength(event, storage, params, media_elasticity=media_elasticity)
    return np.asarray(np.clip(strength * weights * psi, 0.0, 0.96), dtype=np.float64)
