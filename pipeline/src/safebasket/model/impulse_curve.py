from datetime import date

import numpy as np
from numpy.typing import NDArray
from scipy.special import gammainc, gammaincinv

from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.output import TODAY, Propagation
from safebasket.contracts.reference import Parameters, Storage

type Vector = NDArray[np.float64]

_GL_X, _GL_W = np.polynomial.legendre.leggauss(12)
_Q_NODES = 0.5 * (_GL_X + 1.0)
_Q_WEIGHTS = 0.5 * _GL_W


def impulse(
    event: ActiveEvent,
    storage: Storage,
    routes: list[Propagation],
    params: Parameters,
    today: date,
    transit_variances: list[float] | None = None,
    shelf_scale: float = 1.0,
    seizure_scale: float = 1.0,
) -> Vector:
    cfg = params.storages[storage]
    level = event.supply_chain_level
    offsets = np.arange(-TODAY, TODAY + 1, dtype=np.float64)
    age = offsets + (today - event.incident_date).days
    dt = np.array([p.estimated_transit_days for p in routes], dtype=np.float64)[:, None]
    weights = np.array([p.transfer_weight for p in routes], dtype=np.float64)[:, None]
    var_path = (
        np.zeros((len(routes), 1), dtype=np.float64)
        if transit_variances is None
        else np.maximum(0.0, np.asarray(transit_variances, dtype=np.float64)[:, None])
    )
    mean = dt + params.supply_levels[level].dist_lag_days
    shape = np.clip((mean**2) / ((mean**2) / 2.5 + var_path), 1.5, 6.0)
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
    strength = (
        params.severity_base[event.hazard_severity]
        * cfg.hazard_align_multiplier
        * event.scale
        * event.confidence
    )
    return np.asarray(np.clip(strength * weights * psi, 0.0, 0.96), dtype=np.float64)
