import argparse
import json
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

from benchmark_risk_model import load_real_dataset
from scipy.stats import rankdata

from safebasket.contracts.calibration import InspectionRecord
from safebasket.contracts.reference import Storage
from safebasket.model.backtest import predict_inspections
from safebasket.model.calibration import fit_calibration
from safebasket.model.hazard import as_of_events
from safebasket.model.screening import screening_scores
from safebasket.reference import ROOT, reference


def rank_inspections(dataset_dir: Path, day: date) -> dict[str, Any]:
    cities, freight, params = reference(ROOT / "data_ref")
    events, inspections, _, _ = load_real_dataset(dataset_dir)
    train = [r for r in inspections if r.inspection_date < day and r.adcode in cities]
    if not train:
        raise ValueError("Need historical inspections before the ranking date")
    cutoff = max(r.inspection_date for r in train)
    totals: Counter[tuple[str, Storage]] = Counter()
    for r in train:
        totals[r.adcode, r.storage] += r.sample_count
    candidates = [
        InspectionRecord(
            inspection_date=day, adcode=code, storage=storage, sample_count=1, fail_count=0
        )
        for code, storage in sorted(totals)
    ]
    fitted = fit_calibration(
        as_of_events(events, cutoff), train, cities, freight, params, fitted_at=cutoff
    )
    baseline = predict_inspections(
        candidates, events, cities, freight, params, fitted, use_events=True
    )
    ranks = rankdata(-screening_scores(train, candidates, cities), method="min")
    baseline_ranks = rankdata(-baseline, method="min")
    return {
        "usage": "LightGBM 离线抽检优先级，仅覆盖已有历史样本的城市和储运类别，不是食品安全结论",
        "as_of": day.isoformat(),
        "inspection_cutoff": cutoff.isoformat(),
        "candidates": [
            {
                "rank": int(ranks[i]),
                "baseline_rank": int(baseline_ranks[i]),
                "adcode": r.adcode,
                "city": cities[r.adcode].city,
                "storage": r.storage,
                "historical_samples": totals[r.adcode, r.storage],
            }
            for i, r in sorted(enumerate(candidates), key=lambda pair: ranks[pair[0]])
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Offline inspection prioritization")
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--dataset-dir", type=Path, default=ROOT / "data_ref/real_inspections")
    args = parser.parse_args()
    print(json.dumps(rank_inspections(args.dataset_dir, args.day), ensure_ascii=False, indent=2))
