from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import minimize, minimize_scalar
from scipy.special import betaln

from safebasket.contracts.calibration import (
    BaselinePosterior,
    BetaCalibratorParams,
    CalibrationArtifact,
    EvaluationMetrics,
    InspectionRecord,
    LogisticsFlowRecord,
    SeasonalHarmonic,
    StorageCalibration,
)
from safebasket.contracts.event import ActiveEvent, resonance_scale
from safebasket.contracts.freight import Freight
from safebasket.contracts.reference import STORAGES, Adcode, City, Parameters, Storage

from .distribution import ReleaseFlow, release_flows
from .flow_kernel import fit_kernels
from .freight import FreightCosts
from .graph_diffusion import Network
from .impulse_curve import (
    SOFT_CAP_CEILING,
    effective_seizure_half_life,
    event_base_strength,
    media_log_signal,
    pre_exposure_window,
    renewal_psi_batch,
    soft_cap,
)
from .risk_fusion import beta_calibrate, lookup_baseline, seasonal_factor

type Vector = NDArray[np.float64]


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


def _fit_concentration(ns: Vector, ks: Vector, priors: Vector, default: float = 50.0) -> float:
    if len(ns) < 2 or float(ns.sum()) == 0:
        return default
    p = np.clip(priors, 1e-5, 1.0 - 1e-5)

    def neg_ll(log_k: float) -> float:
        kappa = math.exp(log_k)
        a = p * kappa
        b = (1.0 - p) * kappa
        ll = betaln(ks + a, (ns - ks) + b) - betaln(a, b)
        return -float(ll.sum())

    res = minimize_scalar(neg_ll, bounds=(math.log(5.0), math.log(500.0)), method="bounded")
    return float(math.exp(res.x)) if res.success else default


def _fit_eb_from_counts(
    prov_n: dict[str, float],
    prov_k: dict[str, float],
    city_n: dict[str, float],
    city_k: dict[str, float],
    fallback_rate: float = 0.02,
    fallback_prov_strength: float = 50.0,
    fallback_city_strength: float = 50.0,
) -> tuple[float, float, float, dict[str, BaselinePosterior], dict[Adcode, BaselinePosterior]]:
    total_n = sum(prov_n.values())
    total_k = sum(prov_k.values())
    if total_n <= 0:
        return fallback_rate, fallback_prov_strength, fallback_city_strength, {}, {}
    p_nat = float(np.clip((total_k + 0.5) / (total_n + 1.0), 1e-4, 1.0 - 1e-4))

    provs = sorted(prov_n)
    p_ns = np.array([prov_n[p] for p in provs], dtype=np.float64)
    p_ks = np.array([prov_k[p] for p in provs], dtype=np.float64)
    kappa_nat = _fit_concentration(p_ns, p_ks, np.full(len(provs), p_nat))

    prov_posts: dict[str, BaselinePosterior] = {}
    for p in provs:
        alpha = max(1e-4, p_nat * kappa_nat + prov_k[p])
        beta = max(1e-4, (1.0 - p_nat) * kappa_nat + max(0.0, prov_n[p] - prov_k[p]))
        prov_posts[p] = BaselinePosterior(alpha=alpha, beta=beta)

    city_codes = sorted(city_n)
    c_ns = np.array([city_n[c] for c in city_codes], dtype=np.float64)
    c_ks = np.array([city_k[c] for c in city_codes], dtype=np.float64)
    c_priors = np.array([prov_posts[c[:2]].mean for c in city_codes], dtype=np.float64)
    kappa_prov = _fit_concentration(c_ns, c_ks, c_priors)

    city_posts: dict[Adcode, BaselinePosterior] = {}
    for c in city_codes:
        p0 = prov_posts[c[:2]].mean
        alpha = max(1e-4, p0 * kappa_prov + city_k[c])
        beta = max(1e-4, (1.0 - p0) * kappa_prov + max(0.0, city_n[c] - city_k[c]))
        city_posts[c] = BaselinePosterior(alpha=alpha, beta=beta)

    return p_nat, kappa_nat, kappa_prov, prov_posts, city_posts


def fit_empirical_bayes(
    inspections: list[InspectionRecord], cities: dict[str, City]
) -> dict[
    Storage,
    tuple[float, float, float, dict[str, BaselinePosterior], dict[Adcode, BaselinePosterior]],
]:
    by_storage: dict[Storage, list[InspectionRecord]] = defaultdict(list)
    for rec in inspections:
        if rec.adcode in cities:
            by_storage[rec.storage].append(rec)

    result: dict[
        Storage,
        tuple[float, float, float, dict[str, BaselinePosterior], dict[Adcode, BaselinePosterior]],
    ] = {}
    for storage in STORAGES:
        recs = by_storage[storage]
        if not recs:
            result[storage] = (0.02, 50.0, 50.0, {}, {})
            continue
        prov_n: dict[str, float] = defaultdict(float)
        prov_k: dict[str, float] = defaultdict(float)
        city_n: dict[str, float] = defaultdict(float)
        city_k: dict[str, float] = defaultdict(float)
        for r in recs:
            prov = r.adcode[:2]
            prov_n[prov] += float(r.sample_count)
            prov_k[prov] += float(r.fail_count)
            city_n[r.adcode] += float(r.sample_count)
            city_k[r.adcode] += float(r.fail_count)
        result[storage] = _fit_eb_from_counts(prov_n, prov_k, city_n, city_k)
    return result


def fit_beta_calibration(raw_probs: Vector, samples: Vector, fails: Vector) -> BetaCalibratorParams:
    total = float(samples.sum())
    if total <= 0 or len(raw_probs) < 3:
        return BetaCalibratorParams()
    p = np.clip(raw_probs, 1e-6, 1.0 - 1e-6)
    lp = np.log(p)
    l1mp = np.log1p(-p)
    eff_info = min(float(fails.sum()), max(0.0, total - float(fails.sum())))
    reg_strength = max(1e-3, 3.0 / max(eff_info, 1.0))

    def loss(theta: Vector) -> float:
        a, b, c = float(theta[0]), float(theta[1]), float(theta[2])
        logit = np.clip(c + a * lp - b * l1mp, -30.0, 30.0)
        nll = (samples * np.logaddexp(0.0, logit) - fails * logit).sum() / total
        reg = reg_strength * ((a - 1.0) ** 2 + (b - 1.0) ** 2 + c**2)
        return float(nll + reg)

    res = minimize(
        loss,
        x0=np.array([1.0, 1.0, 0.0], dtype=np.float64),
        method="L-BFGS-B",
        bounds=[(0.0, 5.0), (0.0, 5.0), (-10.0, 10.0)],
    )
    a, b, c = (float(v) for v in res.x)
    return BetaCalibratorParams(a=a, b=b, c=c)


def _weighted_roc_auc(probs: Vector, pos: Vector, neg: Vector) -> float | None:
    total_pos = float(pos.sum())
    total_neg = float(neg.sum())
    if total_pos <= 0 or total_neg <= 0:
        return None
    order = np.argsort(probs, kind="mergesort")
    p_s, pos_s, neg_s = probs[order], pos[order], neg[order]
    cum_neg = 0.0
    concordant = 0.0
    i = 0
    n = len(p_s)
    while i < n:
        j = i + 1
        while j < n and p_s[j] == p_s[i]:
            j += 1
        g_pos = float(pos_s[i:j].sum())
        g_neg = float(neg_s[i:j].sum())
        concordant += g_pos * (cum_neg + 0.5 * g_neg)
        cum_neg += g_neg
        i = j
    auc = concordant / (total_pos * total_neg)
    return float(min(1.0, max(0.0, auc)))


def _weighted_pr_auc(probs: Vector, pos: Vector, neg: Vector) -> float | None:
    total_pos = float(pos.sum())
    if total_pos <= 0 or float(neg.sum()) <= 0:
        return None
    order = np.argsort(-probs, kind="mergesort")
    p_s, pos_s, neg_s = probs[order], pos[order], neg[order]
    tp = 0.0
    fp = 0.0
    ap = 0.0
    i = 0
    n = len(p_s)
    while i < n:
        j = i + 1
        while j < n and p_s[j] == p_s[i]:
            j += 1
        g_pos = float(pos_s[i:j].sum())
        g_neg = float(neg_s[i:j].sum())
        tp += g_pos
        fp += g_neg
        if g_pos > 0:
            ap += (g_pos / total_pos) * (tp / (tp + fp))
        i = j
    return float(min(1.0, max(0.0, ap)))


def _top_k_lift(probs: Vector, samples: Vector, fails: Vector, frac: float = 0.10) -> float | None:
    total_n = float(samples.sum())
    total_k = float(fails.sum())
    if total_n <= 0 or total_k <= 0:
        return None
    budget = frac * total_n
    if budget <= 0:
        return None
    base_rate = total_k / total_n
    order = np.argsort(-probs, kind="mergesort")
    starts = np.r_[0, np.flatnonzero(np.diff(probs[order])) + 1]
    group_n = np.add.reduceat(samples[order], starts)
    group_k = np.add.reduceat(fails[order], starts)
    rem = budget
    top_k = 0.0
    for n_i, k_i in zip(group_n, group_k, strict=True):
        if n_i <= 0:
            continue
        take = min(rem, n_i)
        top_k += k_i * (take / n_i)
        rem -= take
        if rem <= 1e-12:
            break
    return float((top_k / budget) / base_rate)


def evaluate_predictions(
    probs: Vector,
    samples: Vector,
    fails: Vector,
    baseline_probs: Vector | None = None,
    n_bins: int = 10,
) -> EvaluationMetrics:
    p = np.clip(np.asarray(probs, dtype=np.float64), 1e-7, 1.0 - 1e-7)
    n = np.asarray(samples, dtype=np.float64)
    k = np.asarray(fails, dtype=np.float64)
    neg = n - k
    total_n = float(n.sum())
    total_k = float(k.sum())
    if total_n <= 0:
        raise ValueError("Cannot evaluate empty inspection set")
    base_rate = total_k / total_n
    log_loss = float(-(k * np.log(p) + neg * np.log1p(-p)).sum() / total_n)
    brier = float((k * ((p - 1.0) ** 2) + neg * (p**2)).sum() / total_n)
    uncertainty = float(base_rate * (1.0 - base_rate))

    bin_ids = np.minimum(n_bins - 1, np.floor(p * n_bins).astype(int))
    reliability = 0.0
    resolution = 0.0
    ece = 0.0
    for b in range(n_bins):
        mask = bin_ids == b
        bn = float(n[mask].sum())
        if bn <= 0:
            continue
        p_bar = float((n[mask] * p[mask]).sum() / bn)
        o_bar = float(k[mask].sum() / bn)
        w = bn / total_n
        reliability += w * ((p_bar - o_bar) ** 2)
        resolution += w * ((o_bar - base_rate) ** 2)
        ece += w * abs(p_bar - o_bar)

    if baseline_probs is not None:
        bp = np.clip(np.asarray(baseline_probs, dtype=np.float64), 1e-7, 1.0 - 1e-7)
        ref_brier = float((k * ((bp - 1.0) ** 2) + neg * (bp**2)).sum() / total_n)
    else:
        ref_brier = uncertainty
    bss = 1.0 - (brier / ref_brier) if ref_brier > 0 else 0.0

    return EvaluationMetrics(
        sample_total=int(round(total_n)),
        fail_total=int(round(total_k)),
        base_rate=float(min(1.0, max(0.0, base_rate))),
        log_loss=max(0.0, log_loss),
        brier_score=max(0.0, brier),
        brier_skill_score=float(bss),
        reliability=max(0.0, reliability),
        resolution=max(0.0, resolution),
        uncertainty=max(0.0, uncertainty),
        ece=max(0.0, ece),
        roc_auc=_weighted_roc_auc(p, k, neg),
        pr_auc=_weighted_pr_auc(p, k, neg),
        top_10pct_lift=_top_k_lift(p, n, k, frac=0.10),
    )


@dataclass(frozen=True)
class _EventTerm:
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


def _prepare_terms(
    records: list[InspectionRecord],
    storage: Storage,
    events: list[ActiveEvent],
    network: Network,
    params: Parameters,
) -> list[list[_EventTerm]]:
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

    terms_by_rec: list[list[_EventTerm]] = []
    for rec in records:
        rec_terms: list[_EventTerm] = []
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
                _EventTerm(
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


type _PsiRec = list[tuple[float, float, float]]


def _psi_for_records(
    terms_by_rec: list[list[_EventTerm]],
    shelf_scale: float,
    seizure_scale: float,
) -> list[_PsiRec]:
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
    result: list[_PsiRec] = []
    pos = 0
    for terms in terms_by_rec:
        rec_psi: _PsiRec = []
        for t in terms:
            psi = float(psis[pos])
            pos += 1
            if psi > 0.0:
                rec_psi.append((t.vol_base_strength, t.media_signal, t.weight * psi))
        result.append(rec_psi)
    return result


def _hazards_from_psi(psi_by_rec: list[_PsiRec], media_weight: float) -> Vector:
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


def _raw_hazards_for_records(
    terms_by_rec: list[list[_EventTerm]],
    shelf_scale: float,
    seizure_scale: float,
    media_weight: float,
) -> Vector:
    return _hazards_from_psi(
        _psi_for_records(terms_by_rec, shelf_scale, seizure_scale), media_weight
    )


def _storage_raw_probs(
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


def _recency_weights(
    recs: list[InspectionRecord],
    ref_date: date,
    half_life_days: float | None,
    anchor_weight: float = 0.30,
) -> Vector:
    if half_life_days is None or not recs:
        return np.ones(len(recs), dtype=np.float64)
    ages = np.array(
        [max(0.0, float((ref_date - r.inspection_date).days)) for r in recs], dtype=np.float64
    )
    decay = np.exp2(-ages / half_life_days)
    samples = np.array([float(r.sample_count) for r in recs], dtype=np.float64)
    total_n = float(samples.sum())
    mean_decay = float((decay * samples).sum() / total_n) if total_n > 0 else 1.0
    return np.asarray((1.0 - anchor_weight) * decay + anchor_weight * mean_decay, dtype=np.float64)


def _fit_weighted_eb(
    recs: list[InspectionRecord],
    weights: Vector,
    fallback: StorageCalibration,
    eff_fails: Vector | None = None,
) -> StorageCalibration:
    prov_n: dict[str, float] = defaultdict(float)
    prov_k: dict[str, float] = defaultdict(float)
    city_n: dict[str, float] = defaultdict(float)
    city_k: dict[str, float] = defaultdict(float)
    for idx, (r, w_i) in enumerate(zip(recs, weights, strict=True)):
        w = float(w_i)
        n_f = float(r.sample_count)
        k_raw = float(r.fail_count) if eff_fails is None else float(eff_fails[idx])
        k_f = min(n_f, max(0.0, k_raw))
        prov = r.adcode[:2]
        prov_n[prov] += w * n_f
        prov_k[prov] += w * k_f
        city_n[r.adcode] += w * n_f
        city_k[r.adcode] += w * k_f
    p_nat, k_nat, k_prov, p_posts, c_posts = _fit_eb_from_counts(
        prov_n,
        prov_k,
        city_n,
        city_k,
        fallback_rate=fallback.national_rate,
        fallback_prov_strength=fallback.province_strength,
        fallback_city_strength=fallback.city_strength,
    )
    return fallback.model_copy(
        update={
            "national_rate": p_nat,
            "province_strength": k_nat,
            "city_strength": k_prov,
            "province_baselines": p_posts,
            "city_baselines": c_posts,
        }
    )


def _select_recency_half_life(
    recs: list[InspectionRecord], fallback: StorageCalibration
) -> float | None:
    dates = sorted({r.inspection_date for r in recs})
    if len(dates) < 4:
        return None
    splits = [dates[int(len(dates) * f)] for f in (0.4, 0.6, 0.8)]
    grid: tuple[float | None, ...] = (None, 180.0, 90.0, 45.0)
    best_hl: float | None = None
    best_ll = math.inf
    for hl in grid:
        tot_n = 0.0
        tot_nll = 0.0
        for idx_s, c_date in enumerate(splits):
            next_c = splits[idx_s + 1] if idx_s + 1 < len(splits) else dates[-1]
            tr = [r for r in recs if r.inspection_date <= c_date]
            va = [r for r in recs if c_date < r.inspection_date <= next_c]
            if not tr or not va:
                continue
            eb = _fit_weighted_eb(tr, _recency_weights(tr, c_date, hl), fallback)
            for r in va:
                p = min(1.0 - 1e-6, max(1e-6, lookup_baseline(r.adcode, eb).mean))
                tot_nll += -(
                    r.fail_count * math.log(p) + (r.sample_count - r.fail_count) * math.log1p(-p)
                )
                tot_n += float(r.sample_count)
        if tot_n > 0.0:
            ll = tot_nll / tot_n
            if ll < best_ll - 1e-7:
                best_ll = ll
                best_hl = hl
    return best_hl


def _optimize_event_params(
    recs: list[InspectionRecord],
    w_samples: Vector,
    w_fails: Vector,
    base_means: Vector,
    terms_by_rec: list[list[_EventTerm]],
    psi_cache: dict[tuple[float, float], list[_PsiRec]],
    prior_media: float,
    init: tuple[float, float, float, float, float, float, float],
    fit_scales: bool,
    fit_seasonal: bool,
) -> tuple[float, float, float, float, float, float, float, Vector, float]:
    total_wn = float(w_samples.sum())
    eff_info = max(1.0, min(float(w_fails.sum()), max(0.0, total_wn - float(w_fails.sum()))))
    h_scale, h_power, media_w, shelf_scale, seizure_scale, sin1, cos1 = init
    if not fit_seasonal:
        sin1, cos1 = 0.0, 0.0

    def get_psi(sh: float, sz: float) -> list[_PsiRec]:
        key = (sh, sz)
        if key not in psi_cache:
            psi_cache[key] = _psi_for_records(terms_by_rec, sh, sz)
        return psi_cache[key]

    def get_h(sh: float, sz: float, mw: float) -> Vector:
        return _hazards_from_psi(get_psi(sh, sz), mw)

    def obj(
        sh: float,
        sz: float,
        hs: float,
        hp: float,
        mw: float,
        s1: float,
        c1: float,
        penalize_scales: bool,
    ) -> float:
        h_raw = get_h(sh, sz, mw)
        raw_p = np.clip(
            _storage_raw_probs(recs, base_means, h_raw, hs, hp, s1, c1),
            1e-6,
            1.0 - 1e-6,
        )
        nll = (
            -float((w_fails * np.log(raw_p) + (w_samples - w_fails) * np.log1p(-raw_p)).sum())
            / total_wn
        )
        reg = (
            (0.5 / max(total_wn, 1.0)) * (hs**2)
            + 5e-4 * (hp - 1.0) ** 2
            + 5e-4 * (mw - prior_media) ** 2
            + (15.0 / eff_info) * 1e-3 * (s1**2 + c1**2)
        )
        if penalize_scales:
            reg += 2e-4 * ((sh - 1.0) ** 2 + (sz - 1.0) ** 2)
        return nll + reg

    if fit_seasonal:
        res_a = minimize(
            lambda x: obj(
                shelf_scale,
                seizure_scale,
                float(x[0]),
                float(x[1]),
                float(x[2]),
                float(x[3]),
                float(x[4]),
                penalize_scales=False,
            ),
            x0=np.array([h_scale, h_power, media_w, sin1, cos1], dtype=np.float64),
            method="L-BFGS-B",
            bounds=[(0.0, 5.0), (0.3, 2.0), (0.0, 1.5), (-0.6, 0.6), (-0.6, 0.6)],
            options={"maxiter": 25, "ftol": 1e-7},
        )
        h_scale, h_power, media_w, sin1, cos1 = (float(v) for v in res_a.x)
    else:
        res_a = minimize(
            lambda x: obj(
                shelf_scale,
                seizure_scale,
                float(x[0]),
                float(x[1]),
                float(x[2]),
                0.0,
                0.0,
                penalize_scales=False,
            ),
            x0=np.array([h_scale, h_power, media_w], dtype=np.float64),
            method="L-BFGS-B",
            bounds=[(0.0, 5.0), (0.3, 2.0), (0.0, 1.5)],
            options={"maxiter": 25, "ftol": 1e-7},
        )
        h_scale, h_power, media_w = (float(v) for v in res_a.x)
        sin1, cos1 = 0.0, 0.0

    best_obj = obj(
        shelf_scale, seizure_scale, h_scale, h_power, media_w, sin1, cos1, penalize_scales=True
    )
    if fit_scales and h_scale > 1e-5:
        res_b = minimize(
            lambda x: obj(
                float(x[3]),
                float(x[4]),
                float(x[0]),
                float(x[1]),
                float(x[2]),
                sin1,
                cos1,
                penalize_scales=True,
            ),
            x0=np.array([h_scale, h_power, media_w, shelf_scale, seizure_scale], dtype=np.float64),
            method="L-BFGS-B",
            bounds=[(0.0, 5.0), (0.3, 2.0), (0.0, 1.5), (0.25, 4.0), (0.25, 4.0)],
            options={"maxiter": 10, "ftol": 1e-6},
        )
        if float(res_b.fun) <= best_obj:
            h_scale, h_power, media_w, shelf_scale, seizure_scale = (float(v) for v in res_b.x)
            best_obj = float(res_b.fun)

    return (
        h_scale,
        h_power,
        media_w,
        shelf_scale,
        seizure_scale,
        sin1,
        cos1,
        get_h(shelf_scale, seizure_scale, media_w),
        best_obj,
    )


def _run_em_start(
    recs: list[InspectionRecord],
    samples: Vector,
    fails: Vector,
    w_samples: Vector,
    w_fails: Vector,
    weights: Vector,
    base_fit: StorageCalibration,
    init_eb: StorageCalibration,
    terms_by_rec: list[list[_EventTerm]],
    psi_cache: dict[tuple[float, float], list[_PsiRec]],
    prior_media: float,
    iterations: int,
    fixed_scales: tuple[float, float] | None,
    fit_seasonal: bool,
    init_h_scale: float,
) -> tuple[StorageCalibration, float, float, float, float, float, float, float, Vector, float]:
    shelf_scale, seizure_scale = fixed_scales if fixed_scales is not None else (1.0, 1.0)
    if (shelf_scale, seizure_scale) not in psi_cache:
        psi_cache[shelf_scale, seizure_scale] = _psi_for_records(
            terms_by_rec, shelf_scale, seizure_scale
        )
    cur_eb = init_eb
    h_scale, h_power, media_w, sin1, cos1 = init_h_scale, 1.0, prior_media, 0.0, 0.0
    h_cur = _hazards_from_psi(psi_cache[shelf_scale, seizure_scale], prior_media)
    best_obj = math.inf
    for it in range(iterations):
        base_means = np.array(
            [lookup_baseline(r.adcode, cur_eb).mean for r in recs], dtype=np.float64
        )
        h_scale, h_power, media_w, shelf_scale, seizure_scale, sin1, cos1, h_cur, best_obj = (
            _optimize_event_params(
                recs,
                w_samples,
                w_fails,
                base_means,
                terms_by_rec,
                psi_cache,
                prior_media,
                (h_scale, h_power, media_w, shelf_scale, seizure_scale, sin1, cos1),
                fit_scales=fixed_scales is None and it == 0,
                fit_seasonal=fit_seasonal,
            )
        )
        if h_scale <= 1e-6:
            return (
                base_fit,
                0.0,
                1.0,
                prior_media,
                1.0,
                1.0,
                sin1,
                cos1,
                h_cur,
                best_obj,
            )
        harmonic = SeasonalHarmonic(sin1=sin1, cos1=cos1)
        s_fac = np.array(
            [seasonal_factor(r.inspection_date, harmonic) for r in recs], dtype=np.float64
        )
        base_adj = np.clip(base_means * s_fac, 1e-6, 0.99)
        h0 = -np.log1p(-base_adj)
        h_ev = h_scale * np.power(np.maximum(0.0, h_cur), h_power)
        k0 = np.clip(fails * (h0 / np.maximum(h0 + h_ev, 1e-9)), 0.0, samples)
        cur_eb = _fit_weighted_eb(recs, weights, base_fit, eff_fails=k0)
    return (
        cur_eb,
        h_scale,
        h_power,
        media_w,
        shelf_scale,
        seizure_scale,
        sin1,
        cos1,
        h_cur,
        best_obj,
    )


def _em_fit_storage(
    recs: list[InspectionRecord],
    samples: Vector,
    fails: Vector,
    weights: Vector,
    base_fit: StorageCalibration,
    terms_by_rec: list[list[_EventTerm]],
    psi_cache: dict[tuple[float, float], list[_PsiRec]],
    prior_media: float,
    iterations: int = 4,
    fixed_scales: tuple[float, float] | None = None,
    fit_seasonal: bool = False,
) -> tuple[StorageCalibration, float, float, float, float, float, float, float, Vector]:
    w_samples = samples * weights
    w_fails = fails * weights
    total_wn = float(w_samples.sum())
    init_sh, init_sz = fixed_scales if fixed_scales is not None else (1.0, 1.0)
    if (init_sh, init_sz) not in psi_cache:
        psi_cache[init_sh, init_sz] = _psi_for_records(terms_by_rec, init_sh, init_sz)
    h_init = _hazards_from_psi(psi_cache[init_sh, init_sz], prior_media)

    best = _run_em_start(
        recs,
        samples,
        fails,
        w_samples,
        w_fails,
        weights,
        base_fit,
        base_fit,
        terms_by_rec,
        psi_cache,
        prior_media,
        iterations=iterations,
        fixed_scales=fixed_scales,
        fit_seasonal=fit_seasonal,
        init_h_scale=0.0,
    )

    q_mask = h_init < 1e-4
    if float(w_samples[q_mask].sum()) < max(200.0, 0.25 * total_wn):
        thresh = float(np.quantile(h_init, 0.25))
        q_mask = h_init <= max(thresh, 1e-4)
    q_n = float(w_samples[q_mask].sum())
    e_n = float(w_samples[~q_mask].sum())
    if q_n >= max(200.0, 0.20 * total_wn) and e_n >= 50.0:
        p_quiet = float(np.clip((w_fails[q_mask].sum() + 0.5) / (q_n + 1.0), 1e-4, 0.5))
        p_exp = float(np.clip((w_fails[~q_mask].sum() + 0.5) / (e_n + 1.0), 1e-4, 0.95))
        if p_exp > 1.25 * p_quiet:
            quiet_eb = base_fit.model_copy(
                update={"national_rate": p_quiet, "province_baselines": {}, "city_baselines": {}}
            )
            cand = _run_em_start(
                recs,
                samples,
                fails,
                w_samples,
                w_fails,
                weights,
                base_fit,
                quiet_eb,
                terms_by_rec,
                psi_cache,
                prior_media,
                iterations=iterations,
                fixed_scales=fixed_scales,
                fit_seasonal=fit_seasonal,
                init_h_scale=0.5,
            )
            if cand[-1] < best[-1] - 1e-9:
                best = cand

    cur_eb, h_scale, h_power, media_w, shelf_scale, seizure_scale, sin1, cos1, h_cur = best[:9]
    if h_scale > 1e-6 and total_wn > 0.0:
        null_base = np.array(
            [lookup_baseline(r.adcode, base_fit).mean for r in recs], dtype=np.float64
        )
        null_p = np.clip(null_base, 1e-6, 1.0 - 1e-6)
        null_nll = (
            -float((w_fails * np.log(null_p) + (w_samples - w_fails) * np.log1p(-null_p)).sum())
            / total_wn
        )
        cand_base = np.array(
            [lookup_baseline(r.adcode, cur_eb).mean for r in recs], dtype=np.float64
        )
        cand_p = np.clip(
            _storage_raw_probs(recs, cand_base, h_cur, h_scale, h_power, sin1, cos1),
            1e-6,
            1.0 - 1e-6,
        )
        cand_nll = (
            -float((w_fails * np.log(cand_p) + (w_samples - w_fails) * np.log1p(-cand_p)).sum())
            / total_wn
        )
        eff_info = max(2.0, min(float(w_fails.sum()), max(0.0, total_wn - float(w_fails.sum()))))
        bic_margin = (3.0 * math.log(eff_info)) / (2.0 * max(total_wn, 1.0))
        if cand_nll > null_nll - bic_margin:
            return base_fit, 0.0, 1.0, prior_media, 1.0, 1.0, 0.0, 0.0, h_init
    return best[:9]


def _fit_single_storage(
    recs: list[InspectionRecord],
    storage: Storage,
    base_fit: StorageCalibration,
    events: list[ActiveEvent],
    network: Network,
    params: Parameters,
) -> StorageCalibration:
    ref_date = max(r.inspection_date for r in recs)
    half_life = _select_recency_half_life(recs, base_fit)
    weights = _recency_weights(recs, ref_date, half_life)
    eb_fit = _fit_weighted_eb(recs, weights, base_fit) if half_life is not None else base_fit

    samples = np.array([r.sample_count for r in recs], dtype=np.float64)
    fails = np.array([r.fail_count for r in recs], dtype=np.float64)
    total_fails = float(fails.sum())
    unique_dates = sorted({r.inspection_date for r in recs})
    span_days = (unique_dates[-1] - unique_dates[0]).days if len(unique_dates) >= 2 else 0
    fit_seasonal = span_days >= 240 and total_fails >= 30.0
    prior_media = params.media_coverage.prior_elasticity
    terms_by_rec = _prepare_terms(recs, storage, events, network, params)
    psi_cache: dict[tuple[float, float], list[_PsiRec]] = {
        (1.0, 1.0): _psi_for_records(terms_by_rec, 1.0, 1.0)
    }
    h_default = _hazards_from_psi(psi_cache[1.0, 1.0], prior_media)

    if float(h_default.max()) > 0.0:
        cur_eb, h_scale, h_power, media_w, shelf_scale, seizure_scale, sin1, cos1, _ = (
            _em_fit_storage(
                recs,
                samples,
                fails,
                weights,
                eb_fit,
                terms_by_rec,
                psi_cache,
                prior_media,
                iterations=4,
                fixed_scales=None,
                fit_seasonal=fit_seasonal,
            )
        )
        if len(unique_dates) >= 9 and total_fails >= 25.0 and h_scale > 1e-5:
            oof_raw_probs = np.full(len(recs), np.nan)
            for block in np.array_split(np.array(unique_dates), 4)[1:]:
                val_idx = [
                    i for i, r in enumerate(recs) if block[0] <= r.inspection_date <= block[-1]
                ]
                tr_idx = [i for i, r in enumerate(recs) if r.inspection_date < block[0]]
                tr_recs = [recs[i] for i in tr_idx]
                tr_terms = [terms_by_rec[i] for i in tr_idx]
                tr_last = max(r.inspection_date for r in tr_recs)
                tr_half_life = _select_recency_half_life(tr_recs, base_fit)
                tr_weights = _recency_weights(tr_recs, tr_last, tr_half_life)
                tr_base = _fit_weighted_eb(tr_recs, tr_weights, base_fit)
                val_recs = [recs[i] for i in val_idx]
                tr_eb, tr_hs, tr_hp, tr_mw, tr_shelf, tr_seizure, tr_s1, tr_c1, _ = _em_fit_storage(
                    tr_recs,
                    samples[tr_idx],
                    fails[tr_idx],
                    tr_weights,
                    tr_base,
                    tr_terms,
                    {},
                    prior_media,
                    iterations=3,
                    fit_seasonal=(tr_last - unique_dates[0]).days >= 240
                    and float(fails[tr_idx].sum()) >= 30,
                )
                val_psi = _psi_for_records([terms_by_rec[i] for i in val_idx], tr_shelf, tr_seizure)
                val_base = np.array(
                    [lookup_baseline(r.adcode, tr_eb).mean for r in val_recs], dtype=np.float64
                )
                val_h = _hazards_from_psi(val_psi, tr_mw)
                oof_raw_probs[val_idx] = _storage_raw_probs(
                    val_recs, val_base, val_h, tr_hs, tr_hp, tr_s1, tr_c1
                )
            held_out = np.isfinite(oof_raw_probs)
            beta_map = (
                fit_beta_calibration(oof_raw_probs[held_out], samples[held_out], fails[held_out])
                if fails[held_out].sum() >= 25
                else BetaCalibratorParams()
            )
        else:
            beta_map = BetaCalibratorParams()
    else:
        cur_eb = eb_fit
        h_scale, h_power, media_w, shelf_scale, seizure_scale = (
            0.0,
            1.0,
            prior_media,
            1.0,
            1.0,
        )
        if fit_seasonal:
            w_samples = samples * weights
            w_fails = fails * weights
            total_wn = float(w_samples.sum())
            eff_info = max(
                1.0, min(float(w_fails.sum()), max(0.0, total_wn - float(w_fails.sum())))
            )
            base_means = np.array(
                [lookup_baseline(r.adcode, cur_eb).mean for r in recs], dtype=np.float64
            )

            def seasonal_nll(x: Vector) -> float:
                raw_p = np.clip(
                    _storage_raw_probs(
                        recs, base_means, h_default, 0.0, 1.0, float(x[0]), float(x[1])
                    ),
                    1e-6,
                    1.0 - 1e-6,
                )
                nll = (
                    -float(
                        (w_fails * np.log(raw_p) + (w_samples - w_fails) * np.log1p(-raw_p)).sum()
                    )
                    / total_wn
                )
                return nll + (15.0 / eff_info) * 1e-3 * (float(x[0]) ** 2 + float(x[1]) ** 2)

            res_s = minimize(
                seasonal_nll,
                x0=np.array([0.0, 0.0], dtype=np.float64),
                method="L-BFGS-B",
                bounds=[(-0.6, 0.6), (-0.6, 0.6)],
            )
            sin1, cos1 = float(res_s.x[0]), float(res_s.x[1])
        else:
            sin1, cos1 = 0.0, 0.0
        beta_map = BetaCalibratorParams()

    return StorageCalibration(
        national_rate=cur_eb.national_rate,
        province_strength=cur_eb.province_strength,
        city_strength=cur_eb.city_strength,
        baseline_half_life_days=half_life,
        event_hazard_scale=h_scale,
        event_hazard_power=h_power,
        media_hazard_weight=media_w,
        shelf_scale=shelf_scale,
        seizure_scale=seizure_scale,
        seasonal=SeasonalHarmonic(sin1=sin1, cos1=cos1),
        beta_map=beta_map,
        province_baselines=cur_eb.province_baselines,
        city_baselines=cur_eb.city_baselines,
    )


def fit_calibration(
    events: list[ActiveEvent],
    inspections: list[InspectionRecord],
    cities: dict[str, City],
    freight: Freight,
    params: Parameters,
    logistics: list[LogisticsFlowRecord] | None = None,
    fitted_at: date | None = None,
    data_source_note: str = "Empirical calibration",
) -> CalibrationArtifact:
    if not inspections:
        raise ValueError("Cannot calibrate without inspection records")
    fit_date = fitted_at or max(r.inspection_date for r in inspections)

    kernels = (
        fit_kernels(logistics, cities, FreightCosts(freight.matrix, params))
        if logistics
        else freight.kernels
    )
    eb = fit_empirical_bayes(inspections, cities)
    prelim_fits: dict[Storage, StorageCalibration] = {}
    for storage in STORAGES:
        p_nat, k_nat, k_prov, p_posts, c_posts = eb[storage]
        prelim_fits[storage] = StorageCalibration(
            national_rate=p_nat,
            province_strength=k_nat,
            city_strength=k_prov,
            province_baselines=p_posts,
            city_baselines=c_posts,
        )
    network = Network(cities, freight, params, kernels)

    final_fits: dict[Storage, StorageCalibration] = {}
    for storage in STORAGES:
        base_fit = prelim_fits[storage]
        recs = [r for r in inspections if r.storage == storage and r.adcode in cities]
        final_fits[storage] = (
            _fit_single_storage(recs, storage, base_fit, events, network, params)
            if recs
            else base_fit
        )

    return CalibrationArtifact(
        fitted_at=fit_date,
        data_source_note=data_source_note,
        storages=final_fits,
        kernels=kernels,
    )


def _predict_inspections(
    records: list[InspectionRecord],
    events: list[ActiveEvent],
    cities: dict[str, City],
    freight: Freight,
    params: Parameters,
    cal: CalibrationArtifact,
    use_events: bool,
) -> Vector:
    net = Network(cities, freight, params, cal.kernels) if use_events else None
    preds = np.zeros(len(records), dtype=np.float64)
    by_storage: dict[Storage, list[int]] = defaultdict(list)
    for idx, r in enumerate(records):
        by_storage[r.storage].append(idx)

    for storage, idxs in by_storage.items():
        fitted = cal.storages[storage]
        sub_recs = [records[i] for i in idxs]
        base_means = np.array(
            [lookup_baseline(r.adcode, fitted).mean for r in sub_recs], dtype=np.float64
        )
        if use_events and net is not None:
            terms = _prepare_terms(sub_recs, storage, events, net, params)
            h_raw = _raw_hazards_for_records(
                terms, fitted.shelf_scale, fitted.seizure_scale, fitted.media_hazard_weight
            )
            raw_p = _storage_raw_probs(
                sub_recs,
                base_means,
                h_raw,
                fitted.event_hazard_scale,
                fitted.event_hazard_power,
                fitted.seasonal.sin1,
                fitted.seasonal.cos1,
            )
            cal_p = beta_calibrate(raw_p, fitted.beta_map)
        else:
            cal_p = base_means
        for pos, orig_i in enumerate(idxs):
            preds[orig_i] = float(cal_p[pos])
    return preds


def _predict_uncalibrated_physics(
    records: list[InspectionRecord],
    train_insp: list[InspectionRecord],
    events: list[ActiveEvent],
    cities: dict[str, City],
    freight: Freight,
    params: Parameters,
) -> Vector:
    net = Network(cities, freight, params)
    by_storage: dict[Storage, list[int]] = defaultdict(list)
    for idx, r in enumerate(records):
        by_storage[r.storage].append(idx)

    nat_rates: dict[Storage, float] = {}
    for storage in STORAGES:
        sub = [r for r in train_insp if r.storage == storage]
        if sub:
            tot_n = sum(r.sample_count for r in sub)
            tot_k = sum(r.fail_count for r in sub)
            nat_rates[storage] = float(np.clip((tot_k + 0.5) / (tot_n + 1.0), 1e-4, 0.99))
        else:
            nat_rates[storage] = 0.02

    preds = np.zeros(len(records), dtype=np.float64)
    for storage, idxs in by_storage.items():
        sub_recs = [records[i] for i in idxs]
        terms = _prepare_terms(sub_recs, storage, events, net, params)
        h_raw = _raw_hazards_for_records(terms, 1.0, 1.0, params.media_coverage.prior_elasticity)
        h0 = -math.log1p(-nat_rates[storage])
        raw_p = -np.expm1(-(h0 + h_raw))
        for pos, orig_i in enumerate(idxs):
            preds[orig_i] = float(raw_p[pos])
    return preds


def rolling_origin_evaluate(
    events: list[ActiveEvent],
    inspections: list[InspectionRecord],
    cities: dict[str, City],
    freight: Freight,
    params: Parameters,
    logistics: list[LogisticsFlowRecord] | None = None,
    folds: int = 4,
) -> dict[str, EvaluationMetrics]:
    unique_dates = sorted({r.inspection_date for r in inspections if r.adcode in cities})
    if len(unique_dates) < 2:
        raise ValueError("Need at least 2 distinct inspection dates for rolling-origin evaluation")
    eff_folds = max(1, min(folds, len(unique_dates) - 1))
    blocks = [
        [unique_dates[int(idx)] for idx in arr]
        for arr in np.array_split(np.arange(len(unique_dates)), eff_folds + 1)
    ]

    all_n: list[int] = []
    all_k: list[int] = []
    eb_preds: list[float] = []
    phys_preds: list[float] = []
    cal_preds: list[float] = []

    for m in range(1, eff_folds + 1):
        cutoff = blocks[m - 1][-1]
        test_dates = set(blocks[m])
        train_insp = [r for r in inspections if r.adcode in cities and r.inspection_date <= cutoff]
        test_insp = [
            r for r in inspections if r.adcode in cities and r.inspection_date in test_dates
        ]
        if not train_insp or not test_insp:
            continue
        train_events = as_of_events(events, cutoff)
        cal = fit_calibration(
            train_events,
            train_insp,
            cities,
            freight,
            params,
            logistics=[
                r for r in logistics or [] if r.observed_date is None or r.observed_date <= cutoff
            ],
            fitted_at=cutoff,
            data_source_note="rolling_origin_fold",
        )
        raw_eb = fit_empirical_bayes(train_insp, cities)
        raw_eb_cal = cal.model_copy(
            update={
                "storages": {
                    s: cal.storages[s].model_copy(
                        update={
                            "national_rate": raw_eb[s][0],
                            "province_strength": raw_eb[s][1],
                            "city_strength": raw_eb[s][2],
                            "province_baselines": raw_eb[s][3],
                            "city_baselines": raw_eb[s][4],
                        }
                    )
                    for s in STORAGES
                }
            }
        )
        p_eb = _predict_inspections(
            test_insp, events, cities, freight, params, raw_eb_cal, use_events=False
        )
        p_phys = _predict_uncalibrated_physics(
            test_insp, train_insp, events, cities, freight, params
        )
        p_cal = _predict_inspections(
            test_insp, events, cities, freight, params, cal, use_events=True
        )
        for r, pe, pp, pc in zip(test_insp, p_eb, p_phys, p_cal, strict=True):
            all_n.append(r.sample_count)
            all_k.append(r.fail_count)
            eb_preds.append(float(pe))
            phys_preds.append(float(pp))
            cal_preds.append(float(pc))

    n_arr = np.array(all_n, dtype=np.float64)
    k_arr = np.array(all_k, dtype=np.float64)
    eb_arr = np.array(eb_preds, dtype=np.float64)
    phys_arr = np.array(phys_preds, dtype=np.float64)
    cal_arr = np.array(cal_preds, dtype=np.float64)

    return {
        "baseline_eb": evaluate_predictions(eb_arr, n_arr, k_arr),
        "uncalibrated_physics": evaluate_predictions(phys_arr, n_arr, k_arr, baseline_probs=eb_arr),
        "calibrated_model": evaluate_predictions(cal_arr, n_arr, k_arr, baseline_probs=eb_arr),
    }
