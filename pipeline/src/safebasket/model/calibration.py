from __future__ import annotations

import math
from collections.abc import Callable
from datetime import date

import numpy as np
from scipy.optimize import minimize

from safebasket.contracts.calibration import (
    BetaCalibratorParams,
    CalibrationArtifact,
    InspectionRecord,
    LogisticsFlowRecord,
    SeasonalHarmonic,
    StorageCalibration,
)
from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.freight import Freight
from safebasket.contracts.reference import STORAGES, City, Parameters, Storage

from .empirical_bayes import (
    fit_empirical_bayes,
    fit_weighted_eb,
    recency_weights,
    select_recency_half_life,
)
from .flow_kernel import fit_kernels
from .freight import FreightCosts
from .graph_diffusion import Network
from .hazard import (
    EventTerm,
    PsiRec,
    hazards_from_psi,
    prepare_terms,
    psi_for_records,
    storage_raw_probs,
)
from .impulse_curve import (
    Vector,
)
from .risk_fusion import lookup_baseline, seasonal_factor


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


def _optimize_event_params(
    recs: list[InspectionRecord],
    w_samples: Vector,
    w_fails: Vector,
    base_means: Vector,
    terms_by_rec: list[list[EventTerm]],
    psi_cache: dict[tuple[float, float], list[PsiRec]],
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

    def get_psi(sh: float, sz: float) -> list[PsiRec]:
        key = (sh, sz)
        if key not in psi_cache:
            psi_cache[key] = psi_for_records(terms_by_rec, sh, sz)
        return psi_cache[key]

    def get_h(sh: float, sz: float, mw: float) -> Vector:
        return hazards_from_psi(get_psi(sh, sz), mw)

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
            storage_raw_probs(recs, base_means, h_raw, hs, hp, s1, c1),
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
    terms_by_rec: list[list[EventTerm]],
    psi_cache: dict[tuple[float, float], list[PsiRec]],
    prior_media: float,
    iterations: int,
    fixed_scales: tuple[float, float] | None,
    fit_seasonal: bool,
    init_h_scale: float,
) -> tuple[StorageCalibration, float, float, float, float, float, float, float, Vector, float]:
    shelf_scale, seizure_scale = fixed_scales if fixed_scales is not None else (1.0, 1.0)
    if (shelf_scale, seizure_scale) not in psi_cache:
        psi_cache[shelf_scale, seizure_scale] = psi_for_records(
            terms_by_rec, shelf_scale, seizure_scale
        )
    cur_eb = init_eb
    h_scale, h_power, media_w, sin1, cos1 = init_h_scale, 1.0, prior_media, 0.0, 0.0
    h_cur = hazards_from_psi(psi_cache[shelf_scale, seizure_scale], prior_media)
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
        cur_eb = fit_weighted_eb(recs, weights, base_fit, eff_fails=k0)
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
    terms_by_rec: list[list[EventTerm]],
    psi_cache: dict[tuple[float, float], list[PsiRec]],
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
        psi_cache[init_sh, init_sz] = psi_for_records(terms_by_rec, init_sh, init_sz)
    h_init = hazards_from_psi(psi_cache[init_sh, init_sz], prior_media)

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
            storage_raw_probs(recs, cand_base, h_cur, h_scale, h_power, sin1, cos1),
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
    network_at: Callable[[date], Network],
) -> StorageCalibration:
    params = network.params
    ref_date = max(r.inspection_date for r in recs)
    half_life = select_recency_half_life(recs, base_fit)
    weights = recency_weights(recs, ref_date, half_life)
    eb_fit = fit_weighted_eb(recs, weights, base_fit) if half_life is not None else base_fit

    samples = np.array([r.sample_count for r in recs], dtype=np.float64)
    fails = np.array([r.fail_count for r in recs], dtype=np.float64)
    total_fails = float(fails.sum())
    unique_dates = sorted({r.inspection_date for r in recs})
    span_days = (unique_dates[-1] - unique_dates[0]).days if len(unique_dates) >= 2 else 0
    fit_seasonal = span_days >= 240 and total_fails >= 30.0
    prior_media = params.media_coverage.prior_elasticity
    terms_by_rec = prepare_terms(recs, storage, events, network, params)
    psi_cache: dict[tuple[float, float], list[PsiRec]] = {
        (1.0, 1.0): psi_for_records(terms_by_rec, 1.0, 1.0)
    }
    h_default = hazards_from_psi(psi_cache[1.0, 1.0], prior_media)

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
                tr_last = max(r.inspection_date for r in tr_recs)
                tr_half_life = select_recency_half_life(tr_recs, base_fit)
                tr_weights = recency_weights(tr_recs, tr_last, tr_half_life)
                tr_base = fit_weighted_eb(tr_recs, tr_weights, base_fit)
                val_recs = [recs[i] for i in val_idx]
                fold_network = network_at(tr_last)
                if fold_network is network:
                    fold_terms = [terms_by_rec[i] for i in tr_idx + val_idx]
                else:
                    fold_terms = prepare_terms(
                        tr_recs + val_recs, storage, events, fold_network, params
                    )
                tr_eb, tr_hs, tr_hp, tr_mw, tr_shelf, tr_seizure, tr_s1, tr_c1, _ = _em_fit_storage(
                    tr_recs,
                    samples[tr_idx],
                    fails[tr_idx],
                    tr_weights,
                    tr_base,
                    fold_terms[: len(tr_recs)],
                    {},
                    prior_media,
                    iterations=3,
                    fit_seasonal=(tr_last - unique_dates[0]).days >= 240
                    and float(fails[tr_idx].sum()) >= 30,
                )
                val_psi = psi_for_records(fold_terms[len(tr_recs) :], tr_shelf, tr_seizure)
                val_base = np.array(
                    [lookup_baseline(r.adcode, tr_eb).mean for r in val_recs], dtype=np.float64
                )
                val_h = hazards_from_psi(val_psi, tr_mw)
                oof_raw_probs[val_idx] = storage_raw_probs(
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
                    storage_raw_probs(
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
    if fitted_at is not None:
        inspections = [r for r in inspections if r.inspection_date <= fitted_at]
    if not inspections:
        raise ValueError("Cannot calibrate without inspection records")
    fit_date = fitted_at or max(r.inspection_date for r in inspections)

    kernels = (
        fit_kernels(logistics, cities, FreightCosts(freight.matrix, params), as_of=fit_date)
        if logistics is not None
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

    def network_at(cutoff: date) -> Network:
        if not logistics or all(
            r.observed_date is None or r.observed_date <= cutoff for r in logistics
        ):
            return network
        earlier = fit_kernels(logistics, cities, network.costs, as_of=cutoff)
        return Network(cities, freight, params, earlier)

    final_fits: dict[Storage, StorageCalibration] = {}
    for storage in STORAGES:
        base_fit = prelim_fits[storage]
        recs = [r for r in inspections if r.storage == storage and r.adcode in cities]
        final_fits[storage] = (
            _fit_single_storage(recs, storage, base_fit, events, network, network_at)
            if recs
            else base_fit
        )

    return CalibrationArtifact(
        fitted_at=fit_date,
        data_source_note=data_source_note,
        storages=final_fits,
        kernels=kernels,
    )
