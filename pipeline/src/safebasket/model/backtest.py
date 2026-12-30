from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from safebasket.contracts.calibration import (
    CalibrationArtifact,
    EvaluationMetrics,
    InspectionRecord,
    LogisticsFlowRecord,
)
from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.freight import Freight
from safebasket.contracts.reference import STORAGES, City, Parameters, Storage

from .calibration import fit_calibration
from .empirical_bayes import fit_empirical_bayes
from .graph_diffusion import Network
from .hazard import as_of_events, prepare_terms, raw_hazards_for_records, storage_raw_probs
from .impulse_curve import (
    Vector,
)
from .metrics import evaluate_predictions
from .risk_fusion import beta_calibrate, lookup_baseline


def predict_inspections(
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
            terms = prepare_terms(sub_recs, storage, events, net, params)
            h_raw = raw_hazards_for_records(
                terms, fitted.shelf_scale, fitted.seizure_scale, fitted.media_hazard_weight
            )
            raw_p = storage_raw_probs(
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


def predict_uncalibrated_physics(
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
        terms = prepare_terms(sub_recs, storage, events, net, params)
        h_raw = raw_hazards_for_records(terms, 1.0, 1.0, params.media_coverage.prior_elasticity)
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
        p_eb = predict_inspections(
            test_insp, events, cities, freight, params, raw_eb_cal, use_events=False
        )
        p_phys = predict_uncalibrated_physics(
            test_insp, train_insp, events, cities, freight, params
        )
        p_cal = predict_inspections(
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
