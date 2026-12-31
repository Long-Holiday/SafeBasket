import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import minimize

from safebasket.contracts.calibration import LogisticsFlowRecord
from safebasket.contracts.freight import FlowKernel, FlowKernels
from safebasket.contracts.reference import STORAGES, City, Storage

from .freight import FreightCosts, Matrix

POOLED_SHRINKAGE = (3.0, 30.0)
STORAGE_SHRINKAGE = (10.0, 100.0)
COEFFICIENT_RIDGE = 1e-3
TRANSIT_PRIOR_TONS = 50.0


@dataclass(frozen=True)
class _Fit:
    coefficients: Matrix
    supply: Matrix


def same_province(codes: tuple[str, ...]) -> Matrix:
    prefix = np.array([code[:2] for code in codes])
    return np.asarray(prefix[:, None] == prefix[None, :], dtype=np.float64)


def log_affinity(cost: Matrix) -> Matrix:
    off = ~np.eye(len(cost), dtype=bool)
    return np.asarray(-np.log(np.where(off, cost, 1.0)), dtype=np.float64)


def cross_province_affinity(cost: Matrix, home: Matrix) -> Matrix:
    within_province = cost[(home > 0) & (cost > 0)]
    scale = np.median(within_province if within_province.size else cost[cost > 0])
    return np.asarray((home - 1.0) * np.log1p(cost / scale), dtype=np.float64)


def normalize_sources(utility: Matrix) -> Matrix:
    masked = np.where(np.eye(len(utility), dtype=bool), -np.inf, utility)
    share = np.exp(masked - masked.max(axis=0))
    return np.asarray(share / share.sum(axis=0), dtype=np.float64)


def source_shares(kernel: FlowKernel, cost: Matrix, codes: tuple[str, ...]) -> Matrix:
    supply = np.array([kernel.log_supply[code] for code in codes], dtype=np.float64)
    home = same_province(codes)
    return normalize_sources(
        supply[:, None]
        + kernel.cost_elasticity * log_affinity(cost)
        + kernel.home_bias * home
        + kernel.cross_province_elasticity * cross_province_affinity(cost, home)
    )


def observed_batches(
    records: Iterable[LogisticsFlowRecord], codes: tuple[str, ...]
) -> dict[Storage, Matrix]:
    index = {code: i for i, code in enumerate(codes)}
    out = {storage: np.zeros((len(codes), len(codes))) for storage in STORAGES}
    for rec in records:
        if rec.origin_adcode in index and rec.target_adcode in index:
            out[rec.storage][index[rec.origin_adcode], index[rec.target_adcode]] += rec.volume_tons
    return out


def damp_destinations(observed: Matrix) -> Matrix:
    total = observed.sum(axis=0)
    root = np.sqrt(total)
    if not root.any():
        return observed
    weight = np.divide(1.0, root, out=np.zeros_like(root), where=root > 0)
    return np.asarray(observed * weight * (total.sum() / root.sum()), dtype=np.float64)


def _fit(
    features: Matrix,
    observed: Matrix,
    prior: Matrix,
    offset: Matrix,
    provinces: NDArray[np.int64],
    shrinkage: tuple[float, float],
) -> _Fit:
    seen = observed.sum(axis=0) > 0
    if not seen.any():
        return _Fit(prior, offset)
    x, y = features[:, :, seen], observed[:, seen]
    demand, mass = y.sum(axis=0), float(y.sum())
    own = np.eye(len(observed), dtype=bool)[:, seen]
    k, regions = len(features), int(provinces.max()) + 1
    base = np.where(own, -np.inf, offset[:, None])
    ridge = COEFFICIENT_RIDGE * mass + shrinkage[0]

    def objective(theta: Matrix) -> tuple[float, Matrix]:
        beta, region, city = np.split(theta, [k, k + regions])
        utility = np.tensordot(beta, x, 1) + (region[provinces] + city)[:, None] + base
        peak = utility.max(axis=0)
        share = np.exp(utility - peak)
        partition = share.sum(axis=0)
        residual = y - demand * share / partition
        fit = np.where(own, 0.0, y * np.where(own, 0.0, utility)).sum()
        fit -= float(demand @ (peak + np.log(partition)))
        shift, by_city = beta - prior, residual.sum(axis=1)
        penalty = (
            ridge * shift @ shift + shrinkage[0] * region @ region + shrinkage[1] * city @ city
        )
        gradient = np.concatenate(
            [
                np.tensordot(x, residual, 2) - 2.0 * ridge * shift,
                np.bincount(provinces, by_city, regions) - 2.0 * shrinkage[0] * region,
                by_city - 2.0 * shrinkage[1] * city,
            ]
        )
        return (penalty - fit) / mass, -gradient / mass

    start = np.concatenate([prior, np.zeros(regions + len(observed))])
    bounds = [(0.05, 6.0), (0.0, None), (0.0, 6.0)] + [(None, None)] * (len(start) - 3)
    theta = minimize(
        objective, start, jac=True, method="L-BFGS-B", bounds=bounds, options={"maxiter": 500}
    ).x
    beta, region, city = np.split(theta, [k, k + regions])
    return _Fit(beta, np.asarray(offset + region[provinces] + city, dtype=np.float64))


def _transit_scales(
    records: Iterable[LogisticsFlowRecord], days: dict[Storage, Matrix], codes: tuple[str, ...]
) -> dict[Storage, float]:
    index = {code: i for i, code in enumerate(codes)}
    logs: dict[Storage, float] = defaultdict(float)
    tons: dict[Storage, float] = defaultdict(float)
    for rec in records:
        if (
            rec.mean_transit_days is None
            or rec.origin_adcode not in index
            or rec.target_adcode not in index
        ):
            continue
        predicted = float(days[rec.storage][index[rec.origin_adcode], index[rec.target_adcode]])
        logs[rec.storage] += rec.volume_tons * math.log(rec.mean_transit_days / predicted)
        tons[rec.storage] += rec.volume_tons
    return {
        s: min(4.0, max(0.25, math.exp(logs[s] / (tons[s] + TRANSIT_PRIOR_TONS)))) for s in STORAGES
    }


def fit_kernels(
    records: list[LogisticsFlowRecord],
    cities: dict[str, City],
    costs: FreightCosts,
    *,
    as_of: date | None = None,
) -> FlowKernels:
    codes = costs.codes
    history = [
        r for r in records if as_of is None or r.observed_date is None or r.observed_date <= as_of
    ]
    observed = {s: damp_destinations(o) for s, o in observed_batches(history, codes).items()}
    if (history or as_of is None) and not any(o.any() for o in observed.values()):
        raise ValueError("No usable cross-city logistics records")
    provinces = np.unique([code[:2] for code in codes], return_inverse=True)[1]
    n = len(codes)
    size = np.log([float(cities[code].population or 5_000_000) for code in codes])
    hub = np.array([cities[code].hub for code in codes], dtype=np.float64)
    hauls = {s: costs.haul(s) for s in STORAGES}
    home = same_province(codes)

    def features(cost: Matrix) -> Matrix:
        city = [np.repeat((v - v.mean())[:, None], n, axis=1) for v in (size, hub)]
        return np.stack([log_affinity(cost), home, cross_province_affinity(cost, home), *city])

    common = np.mean([hauls[s].cost for s in STORAGES], axis=0)
    pooled = _fit(
        features(common),
        sum(observed.values(), np.zeros((n, n))),
        np.array([1.0, 1.0, 0.0, 0.5, 0.0]),
        np.zeros(n),
        provinces,
        POOLED_SHRINKAGE,
    )
    scales = _transit_scales(history, {s: h.days for s, h in hauls.items()}, codes)
    kernels: FlowKernels = {}
    for storage in STORAGES:
        fit = _fit(
            features(hauls[storage].cost),
            observed[storage],
            pooled.coefficients,
            pooled.supply,
            provinces,
            STORAGE_SHRINKAGE,
        )
        elasticity, bias, cross_elasticity, size_exp, hub_gain = (
            float(b) for b in fit.coefficients
        )
        supply = fit.supply + size_exp * (size - size.mean()) + hub_gain * (hub - hub.mean())
        supply -= supply.mean()
        kernels[storage] = FlowKernel(
            cost_elasticity=round(elasticity, 4),
            home_bias=round(bias, 4),
            cross_province_elasticity=round(cross_elasticity, 4),
            transit_scale=round(scales[storage], 4),
            log_supply={code: round(float(v), 4) for code, v in zip(codes, supply, strict=True)},
        )
    return kernels


def mean_log_share(observed: Matrix, shares: Matrix, floor: float = 1e-6) -> float:
    return float((observed * np.log(np.maximum(shares, floor))).sum() / observed.sum())
