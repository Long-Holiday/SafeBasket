import argparse
import logging
from datetime import UTC, datetime
from pathlib import Path

from .pipeline import run
from .reference import ROOT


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

    return cli


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    args = parser().parse_args()
    print(run(args, datetime.now(UTC)).model_dump_json())
