from __future__ import annotations

import math
from collections import defaultdict
from datetime import date

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.special import betaln

from safebasket.contracts.calibration import (
    BaselinePosterior,
    InspectionRecord,
    StorageCalibration,
)
from safebasket.contracts.reference import STORAGES, Adcode, City, Storage

from .impulse_curve import (
    Vector,
)
from .risk_fusion import lookup_baseline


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


def recency_weights(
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


def fit_weighted_eb(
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


def select_recency_half_life(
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
            eb = fit_weighted_eb(tr, recency_weights(tr, c_date, hl), fallback)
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
