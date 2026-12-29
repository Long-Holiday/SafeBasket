from datetime import date

import numpy as np
from numpy.typing import NDArray
from scipy.special import gammainc

from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.output import TODAY, Propagation
from safebasket.contracts.reference import Food, Parameters

type Vector = NDArray[np.float64]


def impulse(
    event: ActiveEvent, food: Food, routes: list[Propagation], params: Parameters, today: date
) -> Vector:
    cfg = params.categories[food]
    level = event.supply_chain_level
    offsets = np.arange(-TODAY, TODAY + 1, dtype=np.float64)
    age = offsets + (today - event.incident_date).days
    dt = np.array([p.estimated_transit_days for p in routes])[:, None]
    weights = np.array([p.transfer_weight for p in routes])[:, None]
    mean = dt + params.supply_levels[level].dist_lag_days
    arrival = gammainc(2.5, 2.5 * np.maximum(0, age) / mean)
    shelf = np.exp(
        -((np.maximum(0, age - dt) / cfg.weibull_scale_lambda_days) ** cfg.weibull_shape_beta)
    )
    if event.is_seized_or_recalled and event.exposure_or_seizure_date:
        elapsed = np.maximum(0, offsets + (today - event.exposure_or_seizure_date).days)
        floor = cfg.seizure_residual_floor[level]
        shelf *= floor + (1 - floor) * np.exp2(-elapsed / cfg.seizure_half_life_days[level])
    strength = (
        params.severity_base[event.hazard_severity]
        * cfg.hazard_align_multiplier
        * event.scale
        * event.confidence
    )
    return np.asarray(np.clip(strength * weights * arrival * shelf, 0, 0.96), dtype=np.float64)
