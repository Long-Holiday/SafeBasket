import argparse
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

from pydantic import BaseModel, TypeAdapter

from .contracts.calibration import EvaluationMetrics, InspectionRecord, LogisticsFlowRecord
from .contracts.event import (
    ActiveEvent,
)
from .contracts.freight import Freight
from .contracts.reference import City, Parameters
from .pipeline import run
from .reference import ROOT, reference


class Dataset(TypedDict):
    events: list[ActiveEvent]
    inspections: list[InspectionRecord]
    cities: dict[str, City]
    freight: Freight
    params: Parameters
    logistics: list[LogisticsFlowRecord] | None


def _load_records[T: BaseModel](path: Path, model: type[T]) -> list[T]:
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    if path.suffix.lower() == ".jsonl":
        return [model.model_validate_json(line) for line in raw.splitlines() if line.strip()]
    return TypeAdapter(list[model]).validate_json(raw)  # type: ignore[valid-type]


def _dataset(args: argparse.Namespace) -> Dataset:
    cities, freight, params = reference(args.ref_dir.resolve())
    return {
        "events": _load_records(args.events, ActiveEvent),
        "inspections": _load_records(args.inspections, InspectionRecord),
        "cities": cities,
        "freight": freight,
        "params": params,
        "logistics": _load_records(args.logistics, LogisticsFlowRecord) if args.logistics else None,
    }


def _report(metrics: dict[str, EvaluationMetrics]) -> str:
    return json.dumps({k: v.model_dump() for k, v in metrics.items()}, indent=2)


def calibrate_cmd(args: argparse.Namespace) -> str:
    from .model.backtest import rolling_origin_evaluate
    from .model.calibration import fit_calibration

    data = _dataset(args)
    metrics = rolling_origin_evaluate(**data, folds=args.folds)
    artifact = fit_calibration(**data, data_source_note=args.note).model_copy(
        update={"validation_summary": metrics}
    )
    out: Path = args.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(artifact.model_dump_json(indent=2), encoding="utf-8")
    return _report(metrics)


def backtest_cmd(args: argparse.Namespace) -> str:
    from .model.backtest import rolling_origin_evaluate

    return _report(rolling_origin_evaluate(**_dataset(args), folds=args.folds))


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="safebasket")
    sub = cli.add_subparsers(dest="command", required=True)
    command = sub.add_parser("run")
    command.add_argument("--ref-dir", type=Path, default=ROOT / "data_ref")
    command.add_argument("--state-dir", type=Path)
    command.add_argument("--out-dir", type=Path)
    command.add_argument(
        "--archive-dir", type=Path, help="Where each online run keeps its raw data"
    )
    command.add_argument("--calibration", type=Path, help="Optional calibrated artifact JSON")
    command.add_argument("--lookback-hours", type=int, choices=range(24, 505, 24), metavar="HOURS")
    command.add_argument(
        "--queries", nargs="+", metavar="NAME", help="Run only the named RSS query groups"
    )
    command.add_argument("--dry-run", action="store_true", help="Offline validation without writes")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument(
        "--record", type=Path, metavar="DIR", help="Record a live run in a new directory"
    )
    mode.add_argument("--replay", type=Path, metavar="DIR", help="Reprocess a recording offline")
    mode.add_argument(
        "--reextract",
        type=Path,
        metavar="DIR",
        help="Rerun the model on recorded articles without fetching news",
    )
    mode.add_argument("--skip-llm", action="store_true", help="Offline recomputation")
    mode.add_argument(
        "--simulation",
        action="store_true",
        help="Offline with simulation banner; use isolated state/output",
    )

    cal = sub.add_parser("calibrate")
    cal.add_argument("--events", type=Path, required=True)
    cal.add_argument("--inspections", type=Path, required=True)
    cal.add_argument("--logistics", type=Path)
    cal.add_argument("--ref-dir", type=Path, default=ROOT / "data_ref")
    cal.add_argument("--out", type=Path, required=True)
    cal.add_argument("--folds", type=int, default=4)
    cal.add_argument("--note", default="Empirical calibration")

    bt = sub.add_parser("backtest")
    bt.add_argument("--events", type=Path, required=True)
    bt.add_argument("--inspections", type=Path, required=True)
    bt.add_argument("--logistics", type=Path)
    bt.add_argument("--ref-dir", type=Path, default=ROOT / "data_ref")
    bt.add_argument("--folds", type=int, default=4)
    return cli


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    args = parser().parse_args()
    if args.command == "calibrate":
        print(calibrate_cmd(args))
    elif args.command == "backtest":
        print(backtest_cmd(args))
    else:
        print(run(args, datetime.now(UTC)).model_dump_json())
