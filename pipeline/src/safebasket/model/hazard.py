from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

import numpy as np

from safebasket.contracts.calibration import (
    InspectionRecord,
    SeasonalHarmonic,
)
from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.reference import Parameters, Storage

from .distribution import ReleaseFlow, release_flows
from .evidence import SOFT_CAP_CEILING, EventEvidence, event_evidence
from .evidence import as_of_events as as_of_events
from .graph_diffusion import Network, SpreadPath
from .impulse_curve import (
    Vector,
    effective_seizure_half_life,
    pre_exposure_window,
    renewal_psi_batch,
)
from .risk_fusion import seasonal_factor


@dataclass(frozen=True)
class EventTerm:
    age: float
    release_days: int
    dt: float
    weight: float
    var_path: float
    hops: float
    dist_lag: float
    beta: float
    lam_base: float
    seizure_elapsed: float | None
    seizure_floor: float
    seizure_half_life: float
    evidence: EventEvidence
    pre_exposure_days: float
    pre_exposure_gain: float


def prepare_terms(
    records: list[InspectionRecord],
    storage: Storage,
    events: list[ActiveEvent],
    network: Network,
    params: Parameters,
) -> list[list[EventTerm]]:
    cfg = params.storages[storage]
    by_date: dict[date, list[ReleaseFlow]] = {}
    spread_cache: dict[tuple[str, int], tuple[ActiveEvent, dict[str, SpreadPath]]] = {}
    unique_dates = sorted({r.inspection_date for r in records})
    for d in unique_dates:
        by_date[d] = [
            flow
            for event in as_of_events(events, d)
            for flow in release_flows(event, d)
            if storage in flow.event.storages
        ]

    terms_by_rec: list[list[EventTerm]] = []
    for rec in records:
        rec_terms: list[EventTerm] = []
        for flow in by_date[rec.inspection_date]:
            event = flow.event
            key = event.event_id, flow.stage
            cached = spread_cache.get(key)
            if cached is None or cached[0] != event:
                cached = event, network.spread_with_variance(event, storage)
                spread_cache[key] = cached
            hit = cached[1].get(rec.adcode)
            if hit is None:
                continue
            route = hit.propagation
            level = event.supply_chain_level
            w_pre = pre_exposure_window(event, storage, params)
            age = float((rec.inspection_date - event.release_start).days)
            if age <= -w_pre:
                continue
            elapsed: float | None = None
            control = event.control_date(rec.adcode)
            if control is not None:
                elapsed = float(max(0, (rec.inspection_date - control).days))
            rec_terms.append(
                EventTerm(
                    age=age,
                    release_days=event.distribution_plan.release.days
                    if event.distribution_plan
                    else 1,
                    dt=route.estimated_transit_days,
                    weight=route.transfer_weight * flow.fraction,
                    var_path=hit.transit_variance,
                    hops=1.0 + route.redistribution_share,
                    dist_lag=params.supply_levels[level].dist_lag_days,
                    beta=cfg.weibull_shape_beta,
                    lam_base=cfg.weibull_scale_lambda_days,
                    seizure_elapsed=elapsed,
                    seizure_floor=cfg.seizure_residual_floor[level],
                    seizure_half_life=effective_seizure_half_life(event, storage, params),
                    evidence=event_evidence(event, storage, params),
                    pre_exposure_days=w_pre,
                    pre_exposure_gain=params.pre_exposure_gain,
                )
            )
        terms_by_rec.append(rec_terms)
    return terms_by_rec


type PsiRec = list[tuple[EventEvidence, float]]


def psi_for_records(
    terms_by_rec: list[list[EventTerm]],
    shelf_scale: float,
    seizure_scale: float,
) -> list[PsiRec]:
    flat = [t for terms in terms_by_rec for t in terms]
    if not flat:
        return [[] for _ in terms_by_rec]
    days = np.array([t.release_days for t in flat])
    if days.max() > 1:
        flat = [t for t in flat for _ in range(t.release_days)]
    starts = np.cumsum(days) - days
    offsets = np.arange(len(flat)) - np.repeat(starts, days)
    psis = renewal_psi_batch(
        age=np.array([t.age for t in flat], dtype=np.float64) - offsets,
        mean=np.array([t.dt + t.dist_lag for t in flat], dtype=np.float64),
        var_path=np.array([t.var_path for t in flat], dtype=np.float64),
        hops=np.array([t.hops for t in flat], dtype=np.float64),
        beta=np.array([t.beta for t in flat], dtype=np.float64),
        lam=np.array([t.lam_base * shelf_scale for t in flat], dtype=np.float64),
        pre_exposure_days=np.array([t.pre_exposure_days for t in flat], dtype=np.float64),
        pre_exposure_gain=np.array([t.pre_exposure_gain for t in flat], dtype=np.float64),
        seizure_elapsed=np.array(
            [-1.0 if t.seizure_elapsed is None else t.seizure_elapsed for t in flat],
            dtype=np.float64,
        ),
        seizure_floor=np.array([t.seizure_floor for t in flat], dtype=np.float64),
        seizure_half_life=np.array(
            [t.seizure_half_life * seizure_scale for t in flat], dtype=np.float64
        ),
    )
    if days.max() > 1:
        psis = np.add.reduceat(psis, starts) / days
    result: list[PsiRec] = []
    pos = 0
    for terms in terms_by_rec:
        rec_psi: PsiRec = []
        for t in terms:
            psi = float(psis[pos])
            pos += 1
            if psi > 0.0:
                rec_psi.append((t.evidence, t.weight * psi))
        result.append(rec_psi)
    return result


def hazards_from_psi(psi_by_rec: list[PsiRec], media_weight: float) -> Vector:
    out = np.zeros(len(psi_by_rec), dtype=np.float64)
    for i, items in enumerate(psi_by_rec):
        if not items:
            continue
        h_sum = 0.0
        for evidence, w_psi in items:
            p_ev = min(SOFT_CAP_CEILING, max(0.0, evidence.strength(media_weight) * w_psi))
            h_sum += -math.log1p(-p_ev)
        out[i] = h_sum
    return out


def raw_hazards_for_records(
    terms_by_rec: list[list[EventTerm]],
    shelf_scale: float,
    seizure_scale: float,
    media_weight: float,
) -> Vector:
    return hazards_from_psi(psi_for_records(terms_by_rec, shelf_scale, seizure_scale), media_weight)


def storage_raw_probs(
    records: list[InspectionRecord],
    base_means: Vector,
    h_raw: Vector,
    hazard_scale: float,
    hazard_power: float,
    sin1: float,
    cos1: float,
) -> Vector:
    harmonic = SeasonalHarmonic(sin1=sin1, cos1=cos1)
    s_fac = np.array(
        [seasonal_factor(r.inspection_date, harmonic) for r in records], dtype=np.float64
    )
    base_adj = np.clip(base_means * s_fac, 1e-6, 0.99)
    h0 = -np.log1p(-base_adj)
    h_scaled = hazard_scale * np.power(np.maximum(0.0, h_raw), hazard_power)
    return np.asarray(-np.expm1(-(h0 + h_scaled)), dtype=np.float64)
