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

from safebasket.contracts.calibration import (
    EvaluationMetrics,
    InspectionRecord,
    LogisticsFlowRecord,
)
from safebasket.contracts.event import ActiveEvent, Alert, Food, Incident, Report, Source
from safebasket.contracts.freight import FlowKernels, Freight
from safebasket.contracts.output import TODAY
from safebasket.contracts.reference import STORAGES, City, Parameters, Storage
from safebasket.model.backtest import (
    predict_inspections,
    predict_uncalibrated_physics,
    rolling_origin_evaluate,
)
from safebasket.model.calibration import fit_calibration
from safebasket.model.empirical_bayes import fit_empirical_bayes
from safebasket.model.evidence import as_of_events
from safebasket.model.flow_backtest import (
    named_destination_auc,
    provenance_scores,
    replay_destinations,
)
from safebasket.model.flow_kernel import (
    fit_kernels,
    source_shares,
)
from safebasket.model.freight import FreightCosts
from safebasket.model.graph_diffusion import Network
from safebasket.model.hazard import prepare_terms, raw_hazards_for_records
from safebasket.model.impulse_curve import event_signal, impulse
from safebasket.model.metrics import evaluate_predictions
from safebasket.model.screening import screening_scores
from safebasket.publish.emitter import band
from safebasket.reference import ROOT, reference
from safebasket.state.deduplicator import activate

type Vector = NDArray[np.float64]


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


def score_sensitivity(events: list[ActiveEvent], network: Network) -> dict[str, Any]:
    def profile(case: ActiveEvent, storage: Storage) -> tuple[int, int]:
        local = network.spread(case, storage)[case.origin_location.adcode]
        center = case.incident_date + timedelta(days=TODAY)
        curve = event_signal(case, storage, [local], network.params, center).values[0]
        return round(100.0 * float(curve.max())), round(100.0 * float(curve[7]))

    visible = as_of_events(events, date.max)
    comparisons: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for event in visible:
        origin = event.origin_location.adcode
        if (
            origin not in network.index
            or event.confirmed_no_distribution
            or event.distribution_plan
        ):
            continue
        first = min(s.published_at for s in event.media_sources)
        reprints = [
            Source(media=f"模拟转载{i}", url=f"https://example.invalid/{i}", published_at=first)
            for i in range(20)
        ]
        amplified = event.model_copy(update={"media_sources": [*event.media_sources, *reprints]})
        for storage in sorted(event.storages):
            peak, day_7 = profile(event, storage)
            comparisons["extra_20_outlets_peak"].append((peak, profile(amplified, storage)[0]))
            if event.involved_volume_kg is not None:
                masked = event.model_copy(
                    update={"involved_volume_kg": None, "volume_tier": "small_under_100kg"}
                )
                comparisons["withheld_quantity_peak"].append((peak, profile(masked, storage)[0]))
            if event.is_seized_or_recalled:
                untreated = event.model_copy(update={"is_seized_or_recalled": False})
                comparisons["without_control_day_7"].append((day_7, profile(untreated, storage)[1]))

    result: dict[str, Any] = {"event_records": len(events), "unique_events": len(visible)}
    for scenario, pairs in comparisons.items():
        changes = [abs(b - a) for a, b in pairs]
        result[scenario] = {
            "cases": len(pairs),
            "mean_absolute_points": round(float(np.mean(changes)), 3),
            "max_absolute_points": max(changes),
            "band_changes": sum(band(a) != band(b) for a, b in pairs),
        }
    return result


def _record_hazards(
    records: list[InspectionRecord],
    events: list[ActiveEvent],
    cities: dict[str, City],
    freight: Freight,
    params: Parameters,
) -> Vector:
    net = Network(cities, freight, params)
    out = np.zeros(len(records), dtype=np.float64)
    by_storage: dict[Storage, list[int]] = defaultdict(list)
    for idx, rec in enumerate(records):
        by_storage[rec.storage].append(idx)
    for storage, idxs in by_storage.items():
        sub = [records[i] for i in idxs]
        terms = prepare_terms(sub, storage, events, net, params)
        hz = raw_hazards_for_records(terms, 1.0, 1.0, params.media_coverage.prior_elasticity)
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


def _evaluate_real_cv(
    events: list[ActiveEvent],
    inspections: list[InspectionRecord],
    logistics: list[LogisticsFlowRecord],
    cities: dict[str, City],
    freight: Freight,
    params: Parameters,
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

    variant_names = (
        "baseline_eb",
        "uncalibrated",
        "calibrated",
        "lightgbm",
    )
    preds: dict[str, list[float]] = {name: [] for name in variant_names}
    all_n: list[int] = []
    all_k: list[int] = []
    all_storage: list[Storage] = []
    all_exposed: list[bool] = []
    fold_summaries: list[dict[str, Any]] = []

    for m in range(1, eff_folds + 1):
        cutoff = blocks[m - 1][-1]
        test_dates = set(blocks[m])
        train_insp = [r for r in valid_insp if r.inspection_date <= cutoff]
        test_insp = [r for r in valid_insp if r.inspection_date in test_dates]
        if not train_insp or not test_insp:
            continue
        cal = fit_calibration(
            events,
            train_insp,
            cities,
            freight,
            params,
            logistics=logistics,
            fitted_at=cutoff,
            data_source_note="real_cv",
        )
        causal = freight.model_copy(update={"kernels": cal.kernels})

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

        fold_preds = {
            "lightgbm": screening_scores(train_insp, test_insp, cities),
            "baseline_eb": predict_inspections(
                test_insp, events, cities, freight, params, raw_eb_cal, use_events=False
            ),
            "uncalibrated": predict_uncalibrated_physics(
                test_insp, train_insp, events, cities, causal, params
            ),
            "calibrated": predict_inspections(
                test_insp, events, cities, freight, params, cal, use_events=True
            ),
        }
        hazards = _record_hazards(test_insp, events, cities, causal, params)

        for idx, rec in enumerate(test_insp):
            all_n.append(rec.sample_count)
            all_k.append(rec.fail_count)
            all_storage.append(rec.storage)
            all_exposed.append(bool(hazards[idx] > 0.0))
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
                "train_events": len(as_of_events(events, cutoff)),
                "train_samples": sum(r.sample_count for r in train_insp),
                "test_records": len(test_insp),
                "test_samples": sum(r.sample_count for r in test_insp),
                "test_fails": sum(r.fail_count for r in test_insp),
                "exposed_records": int((hazards > 0.0).sum()),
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

    exp_mask = np.array(all_exposed, dtype=bool)
    exposed_report: dict[str, Any] = {
        "record_count": int(exp_mask.sum()),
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
            "calibrated_minus_baseline_eb": _metric_delta(
                exp_metrics["calibrated"], exp_metrics["baseline_eb"]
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
                "calibrated",
                "lightgbm",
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
            "lightgbm_minus_calibrated": _metric_delta(
                overall_metrics["lightgbm"], overall_metrics["calibrated"]
            ),
            "calibrated_minus_baseline_eb": _metric_delta(
                overall_metrics["calibrated"], overall_metrics["baseline_eb"]
            ),
        },
        "event_exposed_subset": exposed_report,
        "per_storage_summary": per_storage,
    }


def run_real_benchmark(dataset_dir: Path, folds: int = 4) -> dict[str, Any]:
    cities, freight, params = reference(ROOT / "data_ref")
    events, inspections, logistics, manifest = load_real_dataset(dataset_dir)
    costs = FreightCosts(freight.matrix, params)
    kernels = fit_kernels(logistics, cities, costs)
    shares = {s: source_shares(kernels[s], costs.haul(s).cost, costs.codes) for s in STORAGES}
    provenance = provenance_scores(logistics, cities, costs, shares)
    network = Network(cities, freight, params, kernels)
    unique = as_of_events(events, date.max)
    cv_report = _evaluate_real_cv(
        events, inspections, logistics, cities, freight, params, folds=folds
    )

    def province_mean(metric: str) -> float:
        return round(float(np.mean([p[metric] for p in provenance.values()])), 4)

    return {
        "note": "Flow and inspection diagnostics only. The public risk index has no ground truth labels.",
        "dataset_summary": {k: v for k, v in manifest.items() if k != "notices"},
        "held_out_province_log_share": provenance,
        "mean_held_out_log_share": province_mean("kernel"),
        "mean_held_out_flow_overlap": province_mean("flow_overlap"),
        "mean_source_shift": province_mean("mean_source_shift"),
        "monotone_lightgbm_residual": {
            "mean_held_out_log_share": province_mean("tree"),
            "mean_held_out_flow_overlap": province_mean("tree_flow_overlap"),
            "mean_source_shift": province_mean("tree_mean_source_shift"),
        },
        "named_event_destinations": named_destination_auc(unique, network, shares),
        "destinations_before_publication": replay_destinations(
            unique, logistics, cities, freight, params
        ),
        "local_score_stress_tests": score_sensitivity(events, network),
        **cv_report,
    }


def _shifted_kernels(freight: Freight) -> FlowKernels:
    return freight.kernels | {
        "frozen": freight.kernels["frozen"].model_copy(
            update={"cost_elasticity": 2.2, "home_bias": 0.8, "transit_scale": 1.2}
        )
    }


def _generate_synthetic_dataset(
    cities: dict[str, City], freight: Freight, params: Parameters
) -> tuple[list[ActiveEvent], list[InspectionRecord], list[LogisticsFlowRecord]]:
    rng = np.random.default_rng(42)
    hubs = [c for c in ("230100", "410100", "370100", "110000", "440100", "510100") if c in cities]
    all_codes = sorted(cities)
    start = date(2026, 1, 1)

    truth = _shifted_kernels(freight)
    net = Network(cities, freight, params, truth)
    shares = source_shares(truth["frozen"], net.costs.haul("frozen").cost, net.codes)
    days = net.costs.haul("frozen").days
    logistics = [
        LogisticsFlowRecord(
            origin_adcode=net.codes[i],
            target_adcode=net.codes[j],
            storage="frozen",
            volume_tons=float(count),
            mean_transit_days=round(1.2 * float(days[i, j]), 3),
        )
        for j in range(0, len(net.codes), 6)
        for i, count in enumerate(rng.multinomial(400, shares[:, j]))
        if count
    ]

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

    true_spreads = {e.event_id: net.spread_with_variance(e, "frozen") for e in events}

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
    cities: dict[str, City], freight: Freight, params: Parameters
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
    net = Network(cities, freight, params)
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
    cities, freight, params = reference(ROOT / "data_ref")
    events, inspections, logistics = _generate_synthetic_dataset(cities, freight, params)
    costs = FreightCosts(freight.matrix, params)
    truth = _shifted_kernels(freight)["frozen"]
    fitted = fit_kernels(logistics, cities, costs)["frozen"]
    metrics = rolling_origin_evaluate(
        events, inspections, cities, freight, params, logistics=logistics, folds=folds
    )
    return {
        "note": "SYNTHETIC GROUND-TRUTH RECOVERY BENCHMARK (not official SAMR inspection data)",
        "kernel_recovery": {
            name: {"true": getattr(truth, name), "fitted": getattr(fitted, name)}
            for name in (
                "cost_elasticity",
                "home_bias",
                "cross_province_elasticity",
                "transit_scale",
            )
        },
        "rolling_origin_cv": {k: v.model_dump() for k, v in metrics.items()},
        "harbin_simulation": _simulation_footprint(cities, freight, params),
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
