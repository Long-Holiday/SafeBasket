from __future__ import annotations

import json
import math
from datetime import date, timedelta

import numpy as np
from pydantic import TypeAdapter

from safebasket.cli import ROOT, reference
from safebasket.contracts.calibration import InspectionRecord, LogisticsFlowRecord
from safebasket.contracts.event import ActiveEvent, Alert, Incident, Report, Source
from safebasket.contracts.reference import City, Edge, Parameters
from safebasket.model.calibration import (
    _prior_flow_matrix,
    _weighted_kl,
    calibrate_logistics,
    fit_calibration,
    rolling_origin_evaluate,
)
from safebasket.model.graph_diffusion import Network
from safebasket.model.impulse_curve import impulse
from safebasket.state.deduplicator import activate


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
        "frozen_pork",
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
                        food_category="frozen_pork",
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
            food_categories=["frozen_pork"],
            specific_foods=["冻猪肉"],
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
                food_category="frozen_pork",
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
    true_spreads = {e.event_id: true_net.spread_with_variance(e, "frozen_pork") for e in events}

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
                    "frozen_pork",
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
                    food_category="frozen_pork",
                    sample_count=n_samp,
                    fail_count=fails,
                    source="synthetic_truth",
                )
            )
    return events, inspections, logistics


def _recordings_footprint(
    cities: dict[str, City], edges: list[Edge], params: Parameters
) -> dict[str, object]:
    rec_root = ROOT / ".recordings"
    reports: list[Report] = []
    for sub in ("20261229", "verification", "holdout", "categories"):
        folder = rec_root / sub
        if not folder.exists():
            continue
        for rp in folder.rglob("reports.json"):
            reports.extend(TypeAdapter(list[Report]).validate_json(rp.read_bytes()))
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
    for food in ("frozen_pork", "fresh_pork"):
        sp = net.spread(harbin, food)
        inferred = sorted(
            (
                (p.transfer_weight, c, cities[c].short)
                for c, p in sp.items()
                if p.relation == "inferred"
            ),
            reverse=True,
        )
        harbin_summary[food] = {
            "total_cities": len(sp),
            "inferred_cities": len(inferred),
            "top_5_inferred": [(c, name, round(w, 4)) for w, c, name in inferred[:5]],
            "beijing_weight": round(sp["110000"].transfer_weight, 4) if "110000" in sp else 0.0,
            "taiyuan_weight": round(sp["140100"].transfer_weight, 4) if "140100" in sp else 0.0,
            "guangzhou_weight": round(sp["440100"].transfer_weight, 4) if "440100" in sp else 0.0,
        }
    return {"harbin_simulation": harbin_summary, "recorded_reports_loaded": len(reports)}


def main() -> None:
    cities, edges, params = reference(ROOT / "data_ref")
    events, inspections, logistics = _generate_synthetic_dataset(cities, edges, params)

    base_net = Network(cities, edges, params)
    obs_by_origin: dict[int, list[tuple[int, float]]] = {}
    for rec in logistics:
        i = base_net.index[rec.origin_adcode]
        j = base_net.index[rec.target_adcode]
        obs_by_origin.setdefault(i, []).append((j, rec.volume_tons))
    uncal_mat = _prior_flow_matrix("frozen_pork", cities, edges, params, {}, 0.0, 1.0, base_net)
    uncal_kl = _weighted_kl(uncal_mat, obs_by_origin)

    hyper, _, out_over = calibrate_logistics(logistics, cities, edges, params)
    mix, r_scale, prior_tons = hyper["frozen_pork"]
    cal_mat = _prior_flow_matrix(
        "frozen_pork",
        cities,
        edges,
        params,
        out_over.get("frozen_pork", {}),
        mix,
        r_scale,
        base_net,
    )
    cal_kl = _weighted_kl(cal_mat, obs_by_origin)

    metrics = rolling_origin_evaluate(
        events, inspections, cities, edges, params, logistics=logistics, folds=4
    )
    report = {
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
        "recordings_footprint": _recordings_footprint(cities, edges, params),
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
