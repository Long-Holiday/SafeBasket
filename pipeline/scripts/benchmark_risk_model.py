from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import TypeAdapter

from safebasket.contracts.event import ActiveEvent, Source
from safebasket.contracts.freight import LogisticsFlowRecord
from safebasket.contracts.output import TODAY
from safebasket.contracts.reference import STORAGES, Storage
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
from safebasket.model.impulse_curve import event_signal
from safebasket.publish.emitter import band
from safebasket.reference import ROOT, reference


def _load_jsonl[T](path: Path, adapter: TypeAdapter[T]) -> list[T]:
    return [
        adapter.validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def load_real_dataset(
    dataset_dir: Path,
) -> tuple[list[ActiveEvent], list[LogisticsFlowRecord], dict[str, Any]]:
    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    events = _load_jsonl(dataset_dir / "events.jsonl", TypeAdapter(ActiveEvent))
    logistics = _load_jsonl(dataset_dir / "logistics.jsonl", TypeAdapter(LogisticsFlowRecord))

    if manifest.get("synthetic") is not False:
        raise ValueError("Dataset manifest must explicitly mark synthetic=false")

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
        raise ValueError(f"Source leakage between events and logistics: {sorted(overlap)[:5]}")

    return events, logistics, manifest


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


def run_benchmark(dataset_dir: Path) -> dict[str, Any]:
    cities, freight, params = reference(ROOT / "data_ref")
    events, logistics, manifest = load_real_dataset(dataset_dir)
    costs = FreightCosts(freight.matrix, params)
    kernels = fit_kernels(logistics, cities, costs)
    shares = {s: source_shares(kernels[s], costs.haul(s).cost, costs.codes) for s in STORAGES}
    provenance = provenance_scores(logistics, cities, costs, shares)
    network = Network(cities, freight, params, kernels)
    unique = as_of_events(events, date.max)

    def province_mean(metric: str) -> float:
        return round(float(np.mean([p[metric] for p in provenance.values()])), 4)

    return {
        "note": "Flow diagnostics only. The public risk index has no ground truth labels.",
        "dataset_summary": {k: v for k, v in manifest.items() if k != "notices"},
        "held_out_province_log_share": provenance,
        "mean_held_out_log_share": province_mean("kernel"),
        "mean_held_out_flow_overlap": province_mean("flow_overlap"),
        "mean_source_shift": province_mean("mean_source_shift"),
        "named_event_destinations": named_destination_auc(unique, network, shares),
        "destinations_before_publication": replay_destinations(
            unique, logistics, cities, freight, params
        ),
        "local_score_stress_tests": score_sensitivity(events, network),
    }


def main() -> None:
    cli = argparse.ArgumentParser(description="Benchmark SafeBasket risk model")
    cli.add_argument("--dataset-dir", type=Path, default=ROOT / "data_ref/real_inspections")
    args = cli.parse_args()
    report = run_benchmark(args.dataset_dir.resolve())
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
