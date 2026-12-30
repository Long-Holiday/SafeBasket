from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

import numpy as np

from safebasket.contracts.calibration import (
    InspectionRecord,
    SeasonalHarmonic,
)
from safebasket.contracts.event import ActiveEvent, resonance_scale
from safebasket.contracts.reference import Parameters, Storage

from .distribution import ReleaseFlow, release_flows
from .graph_diffusion import Network
from .impulse_curve import (
    SOFT_CAP_CEILING,
    Vector,
    effective_seizure_half_life,
    event_base_strength,
    media_log_signal,
    pre_exposure_window,
    renewal_psi_batch,
    soft_cap,
)
from .risk_fusion import seasonal_factor


def as_of_events(events: list[ActiveEvent], as_of: date) -> list[ActiveEvent]:
    causal: list[ActiveEvent] = []
    for event in events:
        if event.incident_date > as_of:
            continue
        sources = [s for s in event.media_sources if s.published_at <= as_of]
        if not sources:
            continue
        seized = event.is_seized_or_recalled
        seizure_date = event.exposure_or_seizure_date
        no_dist = event.confirmed_no_distribution
        if seized and seizure_date is not None and seizure_date > as_of:
            seized = False
            seizure_date = None
            no_dist = False
        weighted, scale = resonance_scale(
            sources, event.involved_volume_kg, event.volume_tier, event.supply_chain_level
        )
        causal.append(
            event.model_copy(
                update={
                    "media_sources": sources,
                    "distribution_plan": event.distribution_plan
                    if event.distribution_plan
                    and any(s.url == event.distribution_plan.source_url for s in sources)
                    else None,
                    "destination_control_sources": {
                        code: url
                        for code, url in event.destination_control_sources.items()
                        if any(s.url == url for s in sources)
                    },
                    "weighted_score": weighted,
                    "scale": scale,
                    "is_seized_or_recalled": seized,
                    "exposure_or_seizure_date": seizure_date,
                    "confirmed_no_distribution": no_dist,
                }
            )
        )
    return causal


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
    vol_base_strength: float
    media_signal: float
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
    spread_cache: dict[tuple[str, int], dict[str, tuple[float, float, float, float]]] = {}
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
            if key not in spread_cache:
                spread = network.spread_with_variance(event, storage)
                spread_cache[key] = {
                    code: (
                        item.propagation.transfer_weight,
                        item.propagation.estimated_transit_days,
                        item.transit_variance,
                        1.0 + item.propagation.redistribution_share,
                    )
                    for code, item in spread.items()
                }
            hit = spread_cache[key].get(rec.adcode)
            if hit is None:
                continue
            weight, dt, var_path, hops = hit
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
                    dt=dt,
                    weight=weight * flow.fraction,
                    var_path=var_path,
                    hops=hops,
                    dist_lag=params.supply_levels[level].dist_lag_days,
                    beta=cfg.weibull_shape_beta,
                    lam_base=cfg.weibull_scale_lambda_days,
                    seizure_elapsed=elapsed,
                    seizure_floor=cfg.seizure_residual_floor[level],
                    seizure_half_life=effective_seizure_half_life(event, storage, params),
                    vol_base_strength=event_base_strength(event, storage, params),
                    media_signal=media_log_signal(event.media_sources, params.media_coverage),
                    pre_exposure_days=w_pre,
                    pre_exposure_gain=params.pre_exposure_gain,
                )
            )
        terms_by_rec.append(rec_terms)
    return terms_by_rec


type PsiRec = list[tuple[float, float, float]]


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
                rec_psi.append((t.vol_base_strength, t.media_signal, t.weight * psi))
        result.append(rec_psi)
    return result


def hazards_from_psi(psi_by_rec: list[PsiRec], media_weight: float) -> Vector:
    out = np.zeros(len(psi_by_rec), dtype=np.float64)
    for i, items in enumerate(psi_by_rec):
        if not items:
            continue
        h_sum = 0.0
        for vol_base, media_sig, w_psi in items:
            strength = soft_cap(vol_base * math.exp(media_weight * media_sig))
            p_ev = min(SOFT_CAP_CEILING, max(0.0, strength * w_psi))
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
