from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from pydantic import TypeAdapter

from safebasket.cli import ROOT, reference
from safebasket.contracts.calibration import (
    EvaluationMetrics,
    InspectionRecord,
    LogisticsFlowRecord,
)
from safebasket.contracts.event import ActiveEvent, Alert, Food, Incident, Report, Source
from safebasket.contracts.reference import (
    STORAGES,
    City,
    Diffusion,
    Edge,
    Parameters,
    Storage,
    StorageParams,
)
from safebasket.model.calibration import (
    _estimate_outbound,
    _outbound_reach_matrix,
    _predict_inspections,
    _predict_uncalibrated_physics,
    _prepare_terms,
    _prior_flow_matrix,
    _raw_hazards_for_records,
    _weighted_kl,
    as_of_events,
    calibrate_logistics,
    evaluate_predictions,
    fit_calibration,
    fit_empirical_bayes,
    rolling_origin_evaluate,
)
from safebasket.model.graph_diffusion import Network
from safebasket.model.impulse_curve import impulse
from safebasket.state.deduplicator import activate

type Vector = NDArray[np.float64]


def _legacy_parameters(current: Parameters) -> Parameters:
    return current.model_copy(
        update={
            "flow_dest_exp": 0.50,
            "flow_radiation_mix": 0.30,
            "flow_distance_power": 0.0,
            "diffusion_exponent": 1.0,
            "spill_volume_exp": 0.0,
            "seizure_volume_exp": 0.0,
            "severity_spill_multiplier": {1: 1.0, 2: 1.0, 3: 1.0, 4: 1.0, 5: 1.0},
            "pre_exposure_gain": 0.0,
            "pre_exposure_volume_exp": 0.0,
            "secondary_redistribution": False,
            "supply_levels": {
                "L1": Diffusion(
                    max_hops=0,
                    max_km=0,
                    diffusion_gain=0.0,
                    dist_lag_days=0.2,
                    explicit_floor=0.0,
                    explicit_gain=0.0,
                    cutoff=0.0,
                    pre_exposure_days=0.0,
                ),
                "L2": Diffusion(
                    max_hops=1,
                    max_km=250.0,
                    diffusion_gain=0.35,
                    dist_lag_days=0.8,
                    explicit_floor=0.55,
                    explicit_gain=0.65,
                    cutoff=0.015,
                    pre_exposure_days=0.0,
                ),
                "L3": Diffusion(
                    max_hops=3,
                    max_km=None,
                    diffusion_gain=0.65,
                    dist_lag_days=1.5,
                    explicit_floor=0.72,
                    explicit_gain=0.85,
                    cutoff=0.02,
                    pre_exposure_days=0.0,
                ),
                "L4": Diffusion(
                    max_hops=None,
                    max_km=None,
                    diffusion_gain=0.90,
                    dist_lag_days=2.0,
                    explicit_floor=0.85,
                    explicit_gain=0.95,
                    cutoff=0.015,
                    pre_exposure_days=0.0,
                ),
            },
            "storages": {
                "chilled": StorageParams(
                    cold_chain_radius_km=550.0,
                    local_retention=0.45,
                    weibull_shape_beta=2.0,
                    weibull_scale_lambda_days=6.5,
                    hazard_align_multiplier=1.00,
                    seizure_half_life_days={"L1": 0.8, "L2": 1.5, "L3": 2.5, "L4": 3.5},
                    seizure_residual_floor={"L1": 0.02, "L2": 0.04, "L3": 0.06, "L4": 0.08},
                ),
                "frozen": StorageParams(
                    cold_chain_radius_km=1800.0,
                    local_retention=0.20,
                    weibull_shape_beta=1.3,
                    weibull_scale_lambda_days=28.0,
                    hazard_align_multiplier=1.05,
                    seizure_half_life_days={"L1": 1.5, "L2": 3.0, "L3": 5.0, "L4": 7.0},
                    seizure_residual_floor={"L1": 0.03, "L2": 0.08, "L3": 0.12, "L4": 0.15},
                ),
                "perishable": StorageParams(
                    cold_chain_radius_km=300.0,
                    local_retention=0.55,
                    weibull_shape_beta=2.3,
                    weibull_scale_lambda_days=4.5,
                    hazard_align_multiplier=1.08,
                    seizure_half_life_days={"L1": 0.7, "L2": 1.2, "L3": 2.0, "L4": 2.5},
                    seizure_residual_floor={"L1": 0.01, "L2": 0.03, "L3": 0.05, "L4": 0.06},
                ),
                "durable": StorageParams(
                    cold_chain_radius_km=1200.0,
                    local_retention=0.30,
                    weibull_shape_beta=1.6,
                    weibull_scale_lambda_days=16.0,
                    hazard_align_multiplier=0.95,
                    seizure_half_life_days={"L1": 1.0, "L2": 2.0, "L3": 3.5, "L4": 4.5},
                    seizure_residual_floor={"L1": 0.02, "L2": 0.05, "L3": 0.08, "L4": 0.10},
                ),
                "live": StorageParams(
                    cold_chain_radius_km=800.0,
                    local_retention=0.40,
                    weibull_shape_beta=1.9,
                    weibull_scale_lambda_days=7.5,
                    hazard_align_multiplier=1.10,
                    seizure_half_life_days={"L1": 0.8, "L2": 1.5, "L3": 3.0, "L4": 4.0},
                    seizure_residual_floor={"L1": 0.02, "L2": 0.05, "L3": 0.08, "L4": 0.10},
                ),
                "ambient": StorageParams(
                    cold_chain_radius_km=2400.0,
                    local_retention=0.15,
                    weibull_shape_beta=1.5,
                    weibull_scale_lambda_days=45.0,
                    hazard_align_multiplier=1.00,
                    seizure_half_life_days={"L1": 1.2, "L2": 2.5, "L3": 4.5, "L4": 6.5},
                    seizure_residual_floor={"L1": 0.02, "L2": 0.05, "L3": 0.08, "L4": 0.10},
                ),
            },
        }
    )


def _load_jsonl[T](path: Path, adapter: TypeAdapter[T]) -> list[T]:
    return [
        adapter.validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def load_real_dataset(
    dataset_dir: Path,
) -> tuple[list[ActiveEvent], list[InspectionRecord], list[LogisticsFlowRecord], dict[str, Any]]:
    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    events = _load_jsonl(dataset_dir / "events.jsonl", TypeAdapter(ActiveEvent))
    inspections = _load_jsonl(dataset_dir / "inspections.jsonl", TypeAdapter(InspectionRecord))
    logistics = _load_jsonl(dataset_dir / "logistics.jsonl", TypeAdapter(LogisticsFlowRecord))

    if manifest.get("synthetic") is not False:
        raise ValueError("Dataset manifest must explicitly mark synthetic=false")
    if any(r.source and "synthetic" in r.source.lower() for r in inspections):
        raise ValueError("Synthetic inspection record found in real benchmark dataset")
    if not inspections:
        raise ValueError("Real inspection dataset is empty")

    notices: list[dict[str, Any]] = manifest.get("notices", [])
    if not notices:
        raise ValueError("Manifest missing notice provenance entries")
    target_notices = [n for n in notices if n.get("role") == "inspection_target"]
    if not target_notices:
        raise ValueError("Manifest missing inspection_target notices")
    for notice in notices:
        gov_url = str(notice.get("gov_url", ""))
        if ".gov.cn" not in gov_url:
            raise ValueError(f"Notice missing official .gov.cn provenance: {notice.get('title')}")

    target_urls = {
        u
        for n in target_notices
        for u in (str(n.get("gov_url", "")), str(n.get("mirror_url", "")))
        if u
    }
    event_urls = {s.url for ev in events for s in ev.media_sources}
    overlap = target_urls & event_urls
    if overlap or manifest.get("source_overlap_count", 0) != 0:
        raise ValueError(f"Source leakage between events and inspections: {sorted(overlap)[:5]}")

    prov_rates: dict[str, dict[str, Any]] = manifest.get("province_match_rates", {})
    for prov, stats in prov_rates.items():
        diff = abs(
            float(stats["qualified_city_match_rate"]) - float(stats["unqualified_city_match_rate"])
        )
        if diff > 0.25:
            raise ValueError(f"Asymmetric city match rate in {prov}: diff={diff:.4f}")

    return events, inspections, logistics, manifest


def _evaluate_real_logistics(
    logistics: list[LogisticsFlowRecord],
    cities: dict[str, City],
    edges: list[Edge],
    current_params: Parameters,
    legacy_params: Parameters,
) -> dict[str, Any]:
    if not logistics:
        return {"overall": None, "by_storage": {}}
    base_net = Network(cities, edges, current_params)
    leg_net = Network(cities, edges, legacy_params)
    edge_set = {(e.source, e.target) for e in edges}
    hyper, _, _ = calibrate_logistics(logistics, cities, edges, current_params)
    by_storage: dict[str, Any] = {}
    tot_vol = 0.0
    tot_leg_dir = tot_cur_dir = 0.0
    tot_dir_vol = 0.0
    tot_leg_mh = tot_cur_mh = tot_cal_mh = 0.0

    for storage in STORAGES:
        obs_pairs: dict[tuple[str, str], float] = defaultdict(float)
        for rec in logistics:
            if (
                rec.storage == storage
                and rec.origin_adcode in cities
                and rec.target_adcode in cities
            ):
                obs_pairs[rec.origin_adcode, rec.target_adcode] += rec.volume_tons
        if not obs_pairs:
            continue
        obs_by_origin: dict[int, list[tuple[int, float]]] = defaultdict(list)
        obs_direct: dict[int, list[tuple[int, float]]] = defaultdict(list)
        dir_vol = 0.0
        for (src, dst), vol in obs_pairs.items():
            i, j = base_net.index[src], base_net.index[dst]
            obs_by_origin[i].append((j, vol))
            if (src, dst) in edge_set:
                obs_direct[i].append((j, vol))
                dir_vol += vol
        vol_sum = sum(obs_pairs.values())
        mix, r_scale, p_tons = hyper[storage]

        leg_mat = _prior_flow_matrix(
            storage,
            cities,
            edges,
            legacy_params,
            {},
            legacy_params.flow_radiation_mix,
            1.0,
            leg_net,
        )
        cur_mat = _prior_flow_matrix(
            storage,
            cities,
            edges,
            current_params,
            {},
            current_params.flow_radiation_mix,
            1.0,
            base_net,
        )
        leg_dir_kl = _weighted_kl(leg_mat, obs_direct) if dir_vol > 0 else 0.0
        cur_dir_kl = _weighted_kl(cur_mat, obs_direct) if dir_vol > 0 else 0.0
        leg_mh_kl = _weighted_kl(_outbound_reach_matrix(leg_mat, leg_net.eta), obs_by_origin)
        cur_mh_kl = _weighted_kl(_outbound_reach_matrix(cur_mat, base_net.eta), obs_by_origin)

        origins = sorted(obs_by_origin)
        n_folds = min(4, len(origins))
        if n_folds >= 2:
            origin_folds = [set(map(int, arr)) for arr in np.array_split(origins, n_folds)]
            cal_kl_sum = 0.0
            for holdout in origin_folds:
                train_pairs = {
                    (s, d): v for (s, d), v in obs_pairs.items() if base_net.index[s] not in holdout
                }
                fold_out = _estimate_outbound(train_pairs, cities, current_params, edges, storage)
                cal_mat = _prior_flow_matrix(
                    storage, cities, edges, current_params, fold_out, mix, r_scale, base_net
                )
                test_obs = {i: obs_by_origin[i] for i in holdout}
                cal_kl_sum += _weighted_kl(_outbound_reach_matrix(cal_mat, base_net.eta), test_obs)
            cal_mh_kl = cal_kl_sum / len(origin_folds)
        else:
            cal_mh_kl = cur_mh_kl

        by_storage[storage] = {
            "edges": len(obs_pairs),
            "batches": int(round(vol_sum)),
            "direct_edge_share": round(dir_vol / vol_sum, 4) if vol_sum > 0 else 0.0,
            "legacy_direct_kl": round(leg_dir_kl, 5),
            "current_direct_kl": round(cur_dir_kl, 5),
            "legacy_multihop_kl": round(leg_mh_kl, 5),
            "current_multihop_kl": round(cur_mh_kl, 5),
            "calibrated_multihop_cv_kl": round(cal_mh_kl, 5),
            "current_vs_legacy_multihop_delta": round(cur_mh_kl - leg_mh_kl, 5),
            "selected_hyper": {
                "flow_radiation_mix": mix,
                "radius_scale": r_scale,
                "logistics_prior_tons": p_tons,
            },
        }
        tot_vol += vol_sum
        tot_dir_vol += dir_vol
        tot_leg_dir += leg_dir_kl * dir_vol
        tot_cur_dir += cur_dir_kl * dir_vol
        tot_leg_mh += leg_mh_kl * vol_sum
        tot_cur_mh += cur_mh_kl * vol_sum
        tot_cal_mh += cal_mh_kl * vol_sum

    overall = (
        {
            "total_batches": int(round(tot_vol)),
            "direct_edge_share": round(tot_dir_vol / tot_vol, 4),
            "legacy_direct_kl": round(tot_leg_dir / tot_dir_vol, 5) if tot_dir_vol > 0 else None,
            "current_direct_kl": round(tot_cur_dir / tot_dir_vol, 5) if tot_dir_vol > 0 else None,
            "legacy_multihop_kl": round(tot_leg_mh / tot_vol, 5),
            "current_multihop_kl": round(tot_cur_mh / tot_vol, 5),
            "calibrated_multihop_cv_kl": round(tot_cal_mh / tot_vol, 5),
            "current_vs_legacy_multihop_delta": round((tot_cur_mh - tot_leg_mh) / tot_vol, 5),
            "calibrated_vs_legacy_multihop_delta": round((tot_cal_mh - tot_leg_mh) / tot_vol, 5),
        }
        if tot_vol > 0
        else None
    )
    return {"overall": overall, "by_storage": by_storage}


def _record_hazards(
    records: list[InspectionRecord],
    events: list[ActiveEvent],
    cities: dict[str, City],
    edges: list[Edge],
    params: Parameters,
) -> Vector:
    net = Network(cities, edges, params)
    out = np.zeros(len(records), dtype=np.float64)
    by_storage: dict[Storage, list[int]] = defaultdict(list)
    for idx, rec in enumerate(records):
        by_storage[rec.storage].append(idx)
    for storage, idxs in by_storage.items():
        sub = [records[i] for i in idxs]
        terms = _prepare_terms(sub, storage, events, net, params)
        hz = _raw_hazards_for_records(terms, 1.0, 1.0, params.media_coverage.prior_elasticity)
        for pos, orig_i in enumerate(idxs):
            out[orig_i] = float(hz[pos])
    return out


def _metric_delta(new: EvaluationMetrics, ref: EvaluationMetrics) -> dict[str, float | None]:
    def diff(a: float | None, b: float | None) -> float | None:
        if a is None or b is None:
            return None
        return round(a - b, 6)

    return {
        "log_loss": diff(new.log_loss, ref.log_loss),
        "brier_score": diff(new.brier_score, ref.brier_score),
        "brier_skill_score": diff(new.brier_skill_score, ref.brier_skill_score),
        "ece": diff(new.ece, ref.ece),
        "roc_auc": diff(new.roc_auc, ref.roc_auc),
        "pr_auc": diff(new.pr_auc, ref.pr_auc),
        "top_10pct_lift": diff(new.top_10pct_lift, ref.top_10pct_lift),
    }


ML_VARIANTS = (
    "logistic",
    "random_forest",
    "gradient_boosting",
    "physics_gbdt",
    "lightgbm",
    "physics_lightgbm",
    "catboost",
    "physics_catboost",
)
BLEND_BASES = ("physics_gbdt", "physics_lightgbm", "physics_catboost")


def _lightgbm(train: Vector, test: Vector, labels: Vector, weights: Vector) -> Vector:
    import lightgbm as lgb

    model = lgb.train(
        {
            "objective": "binary",
            "learning_rate": 0.05,
            "num_leaves": 7,
            "max_depth": 3,
            "min_data_in_leaf": 10,
            "min_sum_hessian_in_leaf": 2.0,
            "lambda_l2": 2.0,
            "seed": 42,
            "deterministic": True,
            "force_col_wise": True,
            "num_threads": 1,
            "verbosity": -1,
        },
        lgb.Dataset(train, label=labels, weight=weights),
        num_boost_round=80,
    )
    return np.asarray(model.predict(test, num_threads=1), dtype=np.float64)


def _catboost(
    train: NDArray[np.object_],
    test: NDArray[np.object_],
    labels: Vector,
    weights: Vector,
    categorical_count: int,
) -> Vector:
    from catboost import CatBoostClassifier

    if np.all(train == train[0]):
        return np.full(len(test), np.average(labels, weights=weights), dtype=np.float64)
    # CatBoost's ordered category statistics count rows, not aggregate batch weights.
    batches = np.repeat(np.arange(len(train)), weights.astype(np.intp))
    np.random.default_rng(42).shuffle(batches)
    model = CatBoostClassifier(
        iterations=80,
        learning_rate=0.05,
        depth=4,
        boosting_type="Ordered",
        boost_from_average=True,
        cat_features=list(range(categorical_count)),
        random_seed=42,
        thread_count=1,
        allow_writing_files=False,
        verbose=False,
    )
    model.fit(train[batches], labels[batches])
    return np.asarray(model.predict_proba(test, thread_count=1)[:, 1], dtype=np.float64)


def _predict_ml(
    train: list[InspectionRecord],
    test: list[InspectionRecord],
    cities: dict[str, City],
    train_hazards: Vector,
    test_hazards: Vector,
    *,
    screening_only: bool = False,
) -> dict[str, Vector]:
    from sklearn.base import clone
    from sklearn.ensemble import GradientBoostingClassifier, RandomForestRegressor
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import OneHotEncoder

    def features(records: list[InspectionRecord]) -> list[list[str]]:
        return [
            [
                cities[r.adcode].province,
                r.adcode,
                r.storage,
                f"{cities[r.adcode].province}:{r.storage}",
            ]
            for r in records
        ]

    if max(r.inspection_date for r in train) >= min(r.inspection_date for r in test):
        raise ValueError("Training must precede testing")
    encoder = OneHotEncoder(handle_unknown="ignore", sparse_output=False)
    categories = np.asarray(features(train), dtype=object)
    test_categories = np.asarray(features(test), dtype=object)
    x = encoder.fit_transform(categories)
    xt = encoder.transform(test_categories)
    n = np.array([r.sample_count for r in train], dtype=float)
    k = np.array([r.fail_count for r in train], dtype=float)
    if k.sum() in (0, n.sum()):
        names = ("physics_gbdt",) if screening_only else ML_VARIANTS
        return {name: np.full(len(test), (k.sum() + 0.5) / (n.sum() + 1)) for name in names}

    weights = np.concatenate([n - k, k])
    mask = weights > 0
    rows = np.vstack([x, x])[mask]
    labels = np.repeat([0.0, 1.0], len(train))[mask]
    weights = weights[mask]
    row_hazards = np.tile(train_hazards, 2)[mask]
    physics_rows = np.column_stack((rows, row_hazards))
    physics_test = np.column_stack((xt, test_hazards))
    boosting = GradientBoostingClassifier(
        n_estimators=80, learning_rate=0.05, max_depth=2, min_samples_leaf=10, random_state=42
    )
    hybrid = clone(boosting).fit(physics_rows, labels, sample_weight=weights)
    hybrid_probs = hybrid.predict_proba(physics_test)[:, 1]
    if screening_only:
        return {"physics_gbdt": hybrid_probs}
    logistic = LogisticRegression(alpha=10.0, tol=1e-8, max_iter=500)
    for classifier in (logistic, boosting):
        classifier.fit(rows, labels, sample_weight=weights)
    forest = RandomForestRegressor(
        n_estimators=200, bootstrap=False, min_samples_leaf=5, max_features=0.5, random_state=42
    )
    forest.fit(x, k / n, sample_weight=n)
    cat_rows = np.vstack([categories, categories])[mask]
    cat_count = categories.shape[1]
    return {
        "logistic": logistic.predict_proba(xt)[:, 1],
        "random_forest": forest.predict(xt),
        "gradient_boosting": boosting.predict_proba(xt)[:, 1],
        "physics_gbdt": hybrid_probs,
        "lightgbm": _lightgbm(rows, xt, labels, weights),
        "physics_lightgbm": _lightgbm(physics_rows, physics_test, labels, weights),
        "catboost": _catboost(cat_rows, test_categories, labels, weights, cat_count),
        "physics_catboost": _catboost(
            np.column_stack((cat_rows, row_hazards)),
            np.column_stack((test_categories, test_hazards)),
            labels,
            weights,
            cat_count,
        ),
    }


def screening_blend(calibrated: Vector, physics_model: Vector) -> Vector:
    return (calibrated + physics_model) / 2.0


def _evaluate_real_cv(
    events: list[ActiveEvent],
    inspections: list[InspectionRecord],
    logistics: list[LogisticsFlowRecord],
    cities: dict[str, City],
    edges: list[Edge],
    current_params: Parameters,
    legacy_params: Parameters,
    folds: int,
) -> dict[str, Any]:
    valid_insp = [r for r in inspections if r.adcode in cities]
    unique_dates = sorted({r.inspection_date for r in valid_insp})
    if len(unique_dates) < 2:
        raise ValueError("Need at least 2 distinct inspection dates")
    eff_folds = max(1, min(folds, len(unique_dates) - 1))
    blocks = [
        [unique_dates[int(idx)] for idx in arr]
        for arr in np.array_split(np.arange(len(unique_dates)), eff_folds + 1)
    ]

    hazards = _record_hazards(valid_insp, events, cities, edges, current_params)
    variant_names = (
        "baseline_eb",
        "legacy_uncalibrated",
        "legacy_calibrated",
        "current_uncalibrated",
        "current_calibrated",
        "current_calibrated_with_logistics",
        *ML_VARIANTS,
        *(f"{name}_blend" for name in BLEND_BASES),
    )
    preds: dict[str, list[float]] = {name: [] for name in variant_names}
    all_n: list[int] = []
    all_k: list[int] = []
    all_storage: list[Storage] = []
    all_exposed_leg: list[bool] = []
    all_exposed_cur: list[bool] = []
    fold_summaries: list[dict[str, Any]] = []

    for m in range(1, eff_folds + 1):
        cutoff = blocks[m - 1][-1]
        test_dates = set(blocks[m])
        tr_idx = [i for i, r in enumerate(valid_insp) if r.inspection_date <= cutoff]
        te_idx = [i for i, r in enumerate(valid_insp) if r.inspection_date in test_dates]
        train_insp = [valid_insp[i] for i in tr_idx]
        test_insp = [valid_insp[i] for i in te_idx]
        if not train_insp or not test_insp:
            continue
        train_events = as_of_events(events, cutoff)
        fold_logistics = [
            r for r in logistics if r.observed_date is None or r.observed_date <= cutoff
        ]
        leg_cal = fit_calibration(
            train_events,
            train_insp,
            cities,
            edges,
            legacy_params,
            logistics=None,
            fitted_at=cutoff,
            data_source_note="real_cv_legacy",
        )
        cur_cal = fit_calibration(
            train_events,
            train_insp,
            cities,
            edges,
            current_params,
            logistics=None,
            fitted_at=cutoff,
            data_source_note="real_cv_current",
        )
        cur_log_cal = fit_calibration(
            train_events,
            train_insp,
            cities,
            edges,
            current_params,
            logistics=fold_logistics or None,
            fitted_at=cutoff,
            data_source_note="real_cv_current_logistics",
        )

        raw_eb = fit_empirical_bayes(train_insp, cities)
        raw_eb_cal = cur_cal.model_copy(
            update={
                "storages": {
                    s: cur_cal.storages[s].model_copy(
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

        h_cur = hazards[te_idx]
        fold_preds = {
            **_predict_ml(train_insp, test_insp, cities, hazards[tr_idx], h_cur),
            "baseline_eb": _predict_inspections(
                test_insp, events, cities, edges, current_params, raw_eb_cal, use_events=False
            ),
            "legacy_uncalibrated": _predict_uncalibrated_physics(
                test_insp, train_insp, events, cities, edges, legacy_params
            ),
            "legacy_calibrated": _predict_inspections(
                test_insp, events, cities, edges, legacy_params, leg_cal, use_events=True
            ),
            "current_uncalibrated": _predict_uncalibrated_physics(
                test_insp, train_insp, events, cities, edges, current_params
            ),
            "current_calibrated": _predict_inspections(
                test_insp, events, cities, edges, current_params, cur_cal, use_events=True
            ),
            "current_calibrated_with_logistics": _predict_inspections(
                test_insp, events, cities, edges, current_params, cur_log_cal, use_events=True
            ),
        }
        h_leg = _record_hazards(test_insp, events, cities, edges, legacy_params)
        for name in BLEND_BASES:
            fold_preds[f"{name}_blend"] = screening_blend(
                fold_preds["current_calibrated"], fold_preds[name]
            )

        for idx, rec in enumerate(test_insp):
            all_n.append(rec.sample_count)
            all_k.append(rec.fail_count)
            all_storage.append(rec.storage)
            all_exposed_leg.append(bool(h_leg[idx] > 0.0))
            all_exposed_cur.append(bool(h_cur[idx] > 0.0))
            for name in variant_names:
                preds[name].append(float(fold_preds[name][idx]))

        fold_n = np.array([r.sample_count for r in test_insp], dtype=float)
        fold_k = np.array([r.fail_count for r in test_insp], dtype=float)
        fold_summaries.append(
            {
                "fold": m,
                "log_loss": {
                    name: evaluate_predictions(p, fold_n, fold_k).log_loss
                    for name, p in fold_preds.items()
                },
                "train_cutoff": cutoff.isoformat(),
                "test_date_range": [min(test_dates).isoformat(), max(test_dates).isoformat()],
                "train_events": len(train_events),
                "train_samples": sum(r.sample_count for r in train_insp),
                "test_records": len(test_insp),
                "test_samples": sum(r.sample_count for r in test_insp),
                "test_fails": sum(r.fail_count for r in test_insp),
                "exposed_records_legacy": int((h_leg > 0.0).sum()),
                "exposed_records_current": int((h_cur > 0.0).sum()),
            }
        )

    n_arr = np.array(all_n, dtype=np.float64)
    k_arr = np.array(all_k, dtype=np.float64)
    p_arr = {name: np.array(vals, dtype=np.float64) for name, vals in preds.items()}
    eb_arr = p_arr["baseline_eb"]

    overall_metrics: dict[str, EvaluationMetrics] = {
        name: evaluate_predictions(
            p_arr[name], n_arr, k_arr, baseline_probs=None if name == "baseline_eb" else eb_arr
        )
        for name in variant_names
    }

    exp_mask = np.array(all_exposed_leg, dtype=bool) | np.array(all_exposed_cur, dtype=bool)
    exposed_report: dict[str, Any] = {
        "record_count": int(exp_mask.sum()),
        "legacy_exposed_records": int(sum(all_exposed_leg)),
        "current_exposed_records": int(sum(all_exposed_cur)),
        "sample_total": int(round(float(n_arr[exp_mask].sum()))) if exp_mask.any() else 0,
        "fail_total": int(round(float(k_arr[exp_mask].sum()))) if exp_mask.any() else 0,
        "exposed_sample_fraction": round(float(n_arr[exp_mask].sum() / n_arr.sum()), 4)
        if n_arr.sum() > 0
        else 0.0,
    }
    if exp_mask.any() and float(n_arr[exp_mask].sum()) > 0:
        exp_eb = eb_arr[exp_mask]
        exp_metrics = {
            name: evaluate_predictions(
                p_arr[name][exp_mask],
                n_arr[exp_mask],
                k_arr[exp_mask],
                baseline_probs=None if name == "baseline_eb" else exp_eb,
            )
            for name in variant_names
        }
        exposed_report["metrics"] = {k: v.model_dump() for k, v in exp_metrics.items()}
        exposed_report["comparison_deltas"] = {
            "current_calibrated_minus_legacy_calibrated": _metric_delta(
                exp_metrics["current_calibrated"], exp_metrics["legacy_calibrated"]
            ),
            "current_uncalibrated_minus_legacy_uncalibrated": _metric_delta(
                exp_metrics["current_uncalibrated"], exp_metrics["legacy_uncalibrated"]
            ),
            "current_calibrated_minus_baseline_eb": _metric_delta(
                exp_metrics["current_calibrated"], exp_metrics["baseline_eb"]
            ),
            "current_cal_logistics_minus_legacy_calibrated": _metric_delta(
                exp_metrics["current_calibrated_with_logistics"], exp_metrics["legacy_calibrated"]
            ),
        }

    per_storage: dict[str, Any] = {}
    storage_arr = np.array(all_storage)
    for storage in STORAGES:
        smask = storage_arr == storage
        if not smask.any():
            continue
        sn = n_arr[smask]
        sk = k_arr[smask]
        if float(sk.sum()) <= 0 or float(sn.sum() - sk.sum()) <= 0:
            continue
        seb = eb_arr[smask]
        s_metrics = {
            name: evaluate_predictions(
                p_arr[name][smask], sn, sk, baseline_probs=None if name == "baseline_eb" else seb
            ).model_dump()
            for name in (
                "baseline_eb",
                "legacy_calibrated",
                "current_calibrated",
                "current_calibrated_with_logistics",
                *ML_VARIANTS,
                *(f"{name}_blend" for name in BLEND_BASES),
            )
        }
        per_storage[storage] = {
            "record_count": int(smask.sum()),
            "exposed_records": int((smask & exp_mask).sum()),
            "sample_total": int(round(float(sn.sum()))),
            "fail_total": int(round(float(sk.sum()))),
            "metrics": s_metrics,
        }

    return {
        "folds": fold_summaries,
        "rolling_origin_real_inspections": {k: v.model_dump() for k, v in overall_metrics.items()},
        "comparison_deltas": {
            "catboost_minus_lightgbm": _metric_delta(
                overall_metrics["catboost"], overall_metrics["lightgbm"]
            ),
            "physics_catboost_minus_catboost": _metric_delta(
                overall_metrics["physics_catboost"], overall_metrics["catboost"]
            ),
            "catboost_blend_minus_current_calibrated": _metric_delta(
                overall_metrics["physics_catboost_blend"], overall_metrics["current_calibrated"]
            ),
            "lightgbm_minus_gradient_boosting": _metric_delta(
                overall_metrics["lightgbm"], overall_metrics["gradient_boosting"]
            ),
            "physics_lightgbm_minus_lightgbm": _metric_delta(
                overall_metrics["physics_lightgbm"], overall_metrics["lightgbm"]
            ),
            "lightgbm_blend_minus_current_calibrated": _metric_delta(
                overall_metrics["physics_lightgbm_blend"], overall_metrics["current_calibrated"]
            ),
            "physics_gbdt_minus_gradient_boosting": _metric_delta(
                overall_metrics["physics_gbdt"], overall_metrics["gradient_boosting"]
            ),
            "blend_minus_current_calibrated": _metric_delta(
                overall_metrics["physics_gbdt_blend"], overall_metrics["current_calibrated"]
            ),
            "current_calibrated_minus_legacy_calibrated": _metric_delta(
                overall_metrics["current_calibrated"], overall_metrics["legacy_calibrated"]
            ),
            "current_uncalibrated_minus_legacy_uncalibrated": _metric_delta(
                overall_metrics["current_uncalibrated"], overall_metrics["legacy_uncalibrated"]
            ),
            "current_calibrated_minus_baseline_eb": _metric_delta(
                overall_metrics["current_calibrated"], overall_metrics["baseline_eb"]
            ),
            "current_cal_logistics_minus_legacy_calibrated": _metric_delta(
                overall_metrics["current_calibrated_with_logistics"],
                overall_metrics["legacy_calibrated"],
            ),
        },
        "event_exposed_subset": exposed_report,
        "per_storage_summary": per_storage,
    }


def run_real_benchmark(dataset_dir: Path, folds: int = 4) -> dict[str, Any]:
    cities, edges, current_params = reference(ROOT / "data_ref")
    legacy_params = _legacy_parameters(current_params)
    events, inspections, logistics, manifest = load_real_dataset(dataset_dir)
    logistics_report = _evaluate_real_logistics(
        logistics, cities, edges, current_params, legacy_params
    )
    cv_report = _evaluate_real_cv(
        events, inspections, logistics, cities, edges, current_params, legacy_params, folds=folds
    )
    return {
        "note": "REAL OFFICIAL 2026 CHINESE AMR INSPECTION BENCHMARK (disjoint event & inspection sources)",
        "dataset_summary": {k: v for k, v in manifest.items() if k != "notices"},
        "real_logistics_kl": logistics_report,
        **cv_report,
    }


def _generate_synthetic_dataset(
    cities: dict[str, City], edges: list[Edge], params: Parameters
) -> tuple[list[ActiveEvent], list[InspectionRecord], list[LogisticsFlowRecord]]:
    rng = np.random.default_rng(42)
    hubs = [c for c in ("230100", "410100", "370100", "110000", "440100", "510100") if c in cities]
    all_codes = sorted(cities)
    start = date(2026, 1, 1)

    true_outbound: dict[str, float] = {"23": 1.55, "41": 1.45, "37": 1.35}
    base_net = Network(cities, edges, params)
    true_mat = _prior_flow_matrix(
        "frozen",
        cities,
        edges,
        params,
        true_outbound,
        mix=0.75,
        radius_scale=1.35,
        base_net=base_net,
    )
    logistics: list[LogisticsFlowRecord] = []
    for e in edges:
        if e.source[:2] in ("23", "41", "37") or e.source in hubs:
            i, j = base_net.index[e.source], base_net.index[e.target]
            vol = float(true_mat[i, j] * 80_000.0 * rng.lognormal(0.0, 0.25))
            if vol >= 2.0:
                logistics.append(
                    LogisticsFlowRecord(
                        origin_adcode=e.source,
                        target_adcode=e.target,
                        storage="frozen",
                        volume_tons=round(vol, 2),
                        mean_transit_days=round(e.days * float(rng.uniform(0.9, 1.15)), 3),
                    )
                )

    events: list[ActiveEvent] = []
    for idx in range(28):
        origin = hubs[idx % len(hubs)]
        inc_day = start + timedelta(days=idx * 10 + int(rng.integers(0, 4)))
        pub_day = inc_day + timedelta(days=int(rng.integers(0, 2)))
        seize_day = inc_day + timedelta(days=int(rng.integers(2, 5)))
        dests = [cities[d].location() for d in hubs if d != origin][:1]
        rep = Report(
            title_concise=f"合成测试事件{idx}",
            incident_date=inc_day,
            exposure_or_seizure_date=seize_day,
            is_seized_or_recalled=True,
            foods=[Food(name="冻猪肉", mention="冻猪肉", storage="frozen")],
            hazard_type="pathogen",
            hazard_severity=int(rng.integers(3, 6)),
            supply_chain_level="L3",
            origin_location=cities[origin].location(),
            explicit_destinations=dests,
            involved_volume_kg=float(rng.integers(15_000, 80_000)),
            volume_tier="large_10t_to_100t",
            plain_summary_for_elderly="合成校准验证事件，仅用于算法恢复度基准测试。",
            confidence=0.9,
            media_sources=[
                Source(
                    media="央视新闻",
                    url=f"https://example.org/synth/{idx}",
                    published_at=pub_day,
                )
            ],
        )
        events.append(activate(rep))

    true_cal = fit_calibration(
        events[:1],
        [
            InspectionRecord(
                inspection_date=start,
                adcode=hubs[0],
                storage="frozen",
                sample_count=10,
                fail_count=0,
            )
        ],
        cities,
        edges,
        params,
        logistics=logistics,
        fitted_at=start,
        data_source_note="synthetic_truth",
    )
    true_net = Network(cities, edges, params, true_cal)
    true_spreads = {e.event_id: true_net.spread_with_variance(e, "frozen") for e in events}

    true_city_rate = {
        c: float(0.008 if c[:2] in ("11", "31") else 0.025 if c[:2] in ("44", "45") else 0.015)
        for c in all_codes
    }
    inspections: list[InspectionRecord] = []
    sample_cities = sorted(set(hubs) | set(all_codes[::15]))
    for week in range(40):
        day = start + timedelta(days=week * 7 + 3)
        for code in sample_cities:
            h_ev = 0.0
            for ev in events:
                if ev.incident_date >= day:
                    continue
                hit = true_spreads[ev.event_id].get(code)
                if hit is None:
                    continue
                age_days = (day - ev.incident_date).days
                if age_days > 45:
                    continue
                val = impulse(
                    ev,
                    "frozen",
                    [hit.propagation],
                    params,
                    day,
                    transit_variances=[hit.transit_variance],
                    shelf_scale=1.3,
                    seizure_scale=1.2,
                )[0, 14]
                h_ev += -math.log1p(-float(val))
            h0 = -math.log1p(-true_city_rate[code])
            true_p = float(np.clip(-math.expm1(-(h0 + 0.35 * (h_ev**0.85))), 1e-4, 0.95))
            n_samp = 40
            fails = int(rng.binomial(n_samp, true_p))
            inspections.append(
                InspectionRecord(
                    inspection_date=day,
                    adcode=code,
                    storage="frozen",
                    sample_count=n_samp,
                    fail_count=fails,
                    source="synthetic_truth",
                )
            )
    return events, inspections, logistics


def _simulation_footprint(
    cities: dict[str, City], edges: list[Edge], params: Parameters
) -> dict[str, object]:
    alert = Alert.model_validate_json((ROOT / "pipeline/src/safebasket/harbin.json").read_bytes())
    harbin = activate(
        Report(
            **alert.model_dump(include=set(Incident.model_fields)),
            media_sources=[
                Source(
                    media="模拟数据", url="https://example.org/sim", published_at=date(2026, 12, 29)
                )
            ],
        )
    )
    net = Network(cities, edges, params)
    harbin_summary: dict[str, object] = {}
    for storage in ("frozen", "chilled"):
        sp = net.spread(harbin, storage)
        inferred = sorted(
            (
                (p.transfer_weight, c, cities[c].short)
                for c, p in sp.items()
                if p.relation == "inferred"
            ),
            reverse=True,
        )
        harbin_summary[storage] = {
            "total_cities": len(sp),
            "inferred_cities": len(inferred),
            "top_5_inferred": [(c, name, round(w, 4)) for w, c, name in inferred[:5]],
            "beijing_weight": round(sp["110000"].transfer_weight, 4) if "110000" in sp else 0.0,
            "taiyuan_weight": round(sp["140100"].transfer_weight, 4) if "140100" in sp else 0.0,
            "guangzhou_weight": round(sp["440100"].transfer_weight, 4) if "440100" in sp else 0.0,
        }
    return harbin_summary


def _run_synthetic_benchmark(folds: int) -> dict[str, Any]:
    cities, edges, params = reference(ROOT / "data_ref")
    events, inspections, logistics = _generate_synthetic_dataset(cities, edges, params)
    base_net = Network(cities, edges, params)
    obs_by_origin: dict[int, list[tuple[int, float]]] = {}
    for rec in logistics:
        i = base_net.index[rec.origin_adcode]
        j = base_net.index[rec.target_adcode]
        obs_by_origin.setdefault(i, []).append((j, rec.volume_tons))
    uncal_mat = _prior_flow_matrix("frozen", cities, edges, params, {}, 0.0, 1.0, base_net)
    uncal_kl = _weighted_kl(uncal_mat, obs_by_origin)
    hyper, _, out_over = calibrate_logistics(logistics, cities, edges, params)
    mix, r_scale, prior_tons = hyper["frozen"]
    cal_mat = _prior_flow_matrix(
        "frozen",
        cities,
        edges,
        params,
        out_over.get("frozen", {}),
        mix,
        r_scale,
        base_net,
    )
    cal_kl = _weighted_kl(cal_mat, obs_by_origin)
    metrics = rolling_origin_evaluate(
        events, inspections, cities, edges, params, logistics=logistics, folds=folds
    )
    return {
        "note": "SYNTHETIC GROUND-TRUTH RECOVERY BENCHMARK (not official SAMR inspection data)",
        "logistics_kl": {
            "uncalibrated_gravity_kl": round(uncal_kl, 5),
            "calibrated_hybrid_kl": round(cal_kl, 5),
            "relative_reduction": round((uncal_kl - cal_kl) / max(uncal_kl, 1e-12), 4),
            "selected_hyper": {
                "flow_radiation_mix": mix,
                "radius_scale": r_scale,
                "logistics_prior_tons": prior_tons,
            },
        },
        "rolling_origin_cv": {k: v.model_dump() for k, v in metrics.items()},
        "harbin_simulation": _simulation_footprint(cities, edges, params),
    }


def main() -> None:
    cli = argparse.ArgumentParser(description="Benchmark SafeBasket risk model")
    cli.add_argument("--dataset-dir", type=Path, default=ROOT / "data_ref/real_inspections")
    cli.add_argument("--folds", type=int, default=4)
    cli.add_argument(
        "--synthetic",
        action="store_true",
        help="Run legacy synthetic ground-truth recovery check instead of real inspections",
    )
    args = cli.parse_args()
    report = (
        _run_synthetic_benchmark(args.folds)
        if args.synthetic
        else run_real_benchmark(args.dataset_dir.resolve(), folds=args.folds)
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
