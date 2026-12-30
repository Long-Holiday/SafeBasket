import argparse
import json
import logging
import os
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from pydantic import BaseModel, TypeAdapter

from .contracts.calibration import CalibrationArtifact, InspectionRecord, LogisticsFlowRecord
from .contracts.event import (
    CST,
    ActiveEvent,
    Alert,
    Article,
    EventExtractor,
    Incident,
    Report,
    Source,
    batch_number,
    catalogue,
)
from .contracts.freight import FlowKernel, Freight, FreightMatrix
from .contracts.output import MetaPayload, Status
from .contracts.reference import NATION, Adcode, City, Parameters, Storage, Text
from .extract.deepseek_client import DeepSeek, InvalidExtraction, Refused, Unavailable
from .extract.evidence import confirmed_no_distribution
from .extract.prefilter import Rules, cluster, reviewable, usable
from .ingest.bing import Bing
from .ingest.google import Google, spans
from .ingest.news import Reader, collect
from .model.risk_fusion import Forecast
from .publish.emitter import emit
from .recording import Recorder, Replay
from .state.deduplicator import aggregate
from .state.repository import FileStore, Overrides, Snapshot

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[3]
MAX_READS_PER_GROUP = 3
MAX_PENDING = 600
NOTICES: dict[Status, str | None] = {
    "healthy": None,
    "degraded_ingest": "部分新闻源不可用，曲线仅反映已收录事件，请以监管通报为准。",
    "degraded_llm": "暂停或未完成新报道分析，曲线仅反映已收录事件，请以监管通报为准。",
    "simulation": "模拟演示数据，不是真实预警。",
}


def process(
    groups: list[list[Article]],
    state: Snapshot,
    extractor: EventExtractor,
    enrich: Callable[[Article], Article],
    now: datetime,
    city_names: tuple[str, ...] = (),
) -> tuple[list[Report], Status]:
    reports: list[Report] = []
    status: Status = "healthy"
    processed = 0
    state.pending = []
    known = catalogue(state.events)
    today = now.astimezone(CST).date()
    withheld: list[Article] = []
    withheld_reads: list[Article] = []
    answered = False

    def finish(outcome: Status) -> tuple[list[Report], Status]:
        if withheld and not answered:
            state.pending = [*state.pending, *withheld][:MAX_PENDING]
            return reports, "degraded_llm"
        for item in [*withheld, *withheld_reads]:
            state.seen[item.source.key] = today + timedelta(days=60)
        return reports, outcome

    for index, group in enumerate(groups):
        candidates = list(group)
        article: Article | None = None
        incidents: list[Incident] = []
        readable = invalid = refused = reviewed = False
        for position, original in enumerate(group[:MAX_READS_PER_GROUP]):
            candidates[position] = article = enrich(original)
            if not usable(article):
                continue
            readable = True
            if article.source.key in state.seen or not reviewable(article, city_names):
                continue
            try:
                incidents = extractor.extract(article, today, known)
                answered = reviewed = True
            except Refused as exc:
                logger.warning("Extraction refused, skipping %r: %s", article.title, exc)
                refused = True
            except Unavailable as exc:
                logger.warning("Extraction interrupted: %s", exc)
                state.pending = [
                    *state.pending,
                    *(a for g in groups[index:] for a in g),
                ][:MAX_PENDING]
                return finish("degraded_llm")
            except InvalidExtraction:
                answered = invalid = True
            if incidents:
                break
        if not readable:
            continue
        processed += 1
        if invalid and not incidents:
            status = "degraded_llm"
            state.pending = [*state.pending, *group][:MAX_PENDING]
            continue
        if refused and not reviewed:
            withheld += group
            withheld_reads += candidates
            continue
        if article and incidents:
            known |= catalogue(incidents)
            batch = batch_number(article.evidence) if len(incidents) == 1 else None
            reports.extend(
                Report(
                    **incident.model_dump(),
                    media_sources=[a.source for a in candidates],
                    confirmed_no_distribution=confirmed_no_distribution(article, incident),
                    batch_id=batch,
                )
                for incident in incidents
            )
        for item in [*candidates, *group]:
            state.seen[item.source.key] = today + timedelta(days=60)
    return finish("degraded_ingest" if groups and not processed else status)


def allowance(name: str) -> float:
    return float(os.getenv(name) or "inf")


def gather(
    state: Snapshot,
    cities: dict[str, City],
    rules: Rules,
    now: datetime,
    hours: int | None,
    record_dir: Path | None = None,
    replay: Replay | None = None,
) -> tuple[list[Report], Status]:
    recorder = None
    with ExitStack() as stack:
        if replay:
            articles, failures = replay.articles, replay.inputs.failed_feeds
            hours = replay.inputs.hours
            reader: Reader | Replay = replay
        else:
            if not os.getenv("DEEPSEEK_API_KEY"):
                logger.warning("DEEPSEEK_API_KEY not configured, recomputing only")
                return [], "degraded_llm"
            import httpx
            from googlenewsdecoder import GoogleDecoder

            last = state.meta.last_success
            hours = hours or (48 if last and now - last > timedelta(hours=12) else 24)
            client = stack.enter_context(
                httpx.Client(timeout=8, headers={"User-Agent": "SafeBasket/0.1"})
            )
            google = Google(client, stack.enter_context(GoogleDecoder(timeout=8)))
            bing = Bing(client)
            windows = spans(now, hours)
            feeds = (google, bing, rules.queries, rules.backup, windows, hours)
            if record_dir:
                recorder = Recorder(record_dir)
                articles, failures = collect(*feeds, raw_dir=recorder.rss)
                recorder.start(now, state, len(rules.queries) * len(windows), failures, hours)
            else:
                articles, failures = collect(*feeds)
            reader = Reader(client, google, bing, recorder.page if recorder else None)
        extractor: DeepSeek | Replay
        if replay and not replay.reextract:
            extractor = replay
        else:
            from openai import OpenAI

            api = stack.enter_context(
                OpenAI(
                    api_key=os.environ["DEEPSEEK_API_KEY"],
                    base_url="https://api.deepseek.com",
                    timeout=60,
                    max_retries=0,
                )
            )
            extractor = DeepSeek(
                api,
                cities,
                os.getenv("DEEPSEEK_MODEL") or "deepseek-flash",
                allowance("MAX_LLM_CALLS_PER_RUN"),
                allowance("MAX_DAILY_COST_CNY"),
                state.meta.tokens,
                state.meta.estimated_cny,
                recorder.completion if recorder else None,
                now.astimezone(UTC).date(),
            )

        def enrich(article: Article) -> Article:
            result = reader.enrich(article)
            if recorder:
                recorder.article(article, result, reader.failures)
            return result

        city_names = tuple(c.short for c in cities.values())
        groups = cluster(
            state.pending + articles,
            set(state.seen),
            rules,
            now,
            city_names,
            hours,
        )
        logger.info(
            "RSS: %s articles, %s clusters, %s failed groups", len(articles), len(groups), failures
        )
        locations = tuple(name for city in cities.values() for name in (city.short, *city.counties))
        reports, status = process(groups, state, extractor, enrich, now, locations)
        if record_dir:
            (record_dir / "reports.json").write_bytes(TypeAdapter(list[Report]).dump_json(reports))
        if status == "healthy" and (failures or reader.failures >= 5):
            status = "degraded_ingest"
        if isinstance(extractor, DeepSeek):
            state.meta.tokens = extractor.tokens
            state.meta.estimated_cny = extractor.spent
        else:
            logger.info(
                "Replayed %s responses (%s recorded tokens)", extractor.calls, extractor.tokens
            )
    return reports, status


def reference(path: Path) -> tuple[dict[str, City], Freight, Parameters]:
    rows = TypeAdapter(list[City]).validate_json((path / "cities_340.json").read_bytes())
    cities = {c.adcode: c for c in rows}
    if len(cities) != 340 or len(rows) != 340:
        raise ValueError("Expected 340 distinct cities")
    counties = path / "county_names.json"
    if counties.exists():
        names = TypeAdapter(dict[Adcode, tuple[Text, ...]]).validate_json(counties.read_bytes())
        unique = {name for group in names.values() for name in group}
        if names.keys() - cities.keys() or len(unique) != sum(map(len, names.values())):
            raise ValueError("Unknown city or ambiguous county name")
        for code, group in names.items():
            cities[code].counties = group
    freight = Freight(
        matrix=FreightMatrix.model_validate_json((path / "freight_matrix.json").read_bytes()),
        kernels=TypeAdapter(dict[Storage, FlowKernel]).validate_json(
            (path / "flow_kernels.json").read_bytes()
        ),
    )
    if set(freight.matrix.codes) != set(cities):
        raise ValueError("Freight matrix and city table differ")
    params = Parameters.model_validate(yaml.safe_load((path / "food_params.yaml").read_bytes()))
    return cities, freight, params


def install(stage: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    files = sorted((p for p in stage.rglob("*.json")), key=lambda p: p.name == "meta.json")
    for file in files:
        target = destination / file.relative_to(stage)
        if target.parent.is_symlink():
            raise ValueError("Refusing symlink output")
        target.parent.mkdir(exist_ok=True)
        file.replace(target)


def run(args: argparse.Namespace, now: datetime) -> MetaPayload:
    ref = args.ref_dir.resolve()
    if args.record and args.dry_run:
        raise ValueError("--record requires an online run")
    if (args.record or args.reextract) and not os.getenv("DEEPSEEK_API_KEY"):
        raise ValueError("Recording and re-extraction require DEEPSEEK_API_KEY")
    recording = args.replay or args.reextract
    experiment = args.record or recording
    default_state = ROOT / ".state"
    default_out = ROOT / ("dist/demo" if args.simulation else "web/public/data")
    if experiment:
        target = experiment / next(
            name
            for name, chosen in (
                ("replay", args.replay),
                ("reextract", args.reextract),
                ("online", 1),
            )
            if chosen
        )
        default_state, default_out = target / "state", target / "data"
    directory = (args.state_dir or default_state).resolve()
    out = (args.out_dir or default_out).resolve()
    if args.simulation:
        now = datetime(2026, 12, 29, 6, tzinfo=UTC)
    if (
        out == directory
        or out in directory.parents
        or directory in out.parents
        or ref in (out, directory)
    ):
        raise ValueError("Use separate output, state and reference directories")
    cities, freight, params = reference(ref)
    replay = Replay(recording, cities, bool(args.reextract)) if recording else None
    if replay:
        now, state = replay.inputs.now, replay.inputs.state
    else:
        state = Snapshot() if args.simulation else FileStore(directory).load()
    today = now.astimezone(CST).date()
    state.roll(now)
    if args.simulation:
        alert = Alert.model_validate_json(Path(__file__).with_name("harbin.json").read_bytes())
        source = Source(media="模拟数据", url="https://example.org/simulation", published_at=today)
        report = Report(
            **alert.model_dump(include=set(Incident.model_fields)), media_sources=[source]
        )
        overrides = Overrides(suppress_event_ids=set(), add_events=[report])
    else:
        overrides = Overrides.model_validate(
            yaml.safe_load((ref / "manual_overrides.yaml").read_bytes())
        )
    rules = Rules.model_validate(yaml.safe_load((ref / "rss_queries.yaml").read_bytes()))
    if chosen_queries := getattr(args, "queries", None):
        unknown = [q for q in chosen_queries if q not in rules.queries]
        if unknown:
            raise ValueError(f"Unknown query groups: {unknown}")
        rules = rules.model_copy(
            update={
                "queries": {q: rules.queries[q] for q in chosen_queries},
                "backup": {q: rules.backup[q] for q in chosen_queries},
            }
        )
    for event in [*state.events, *overrides.add_events]:
        locations = [
            *([] if event.origin_location == NATION else [event.origin_location]),
            *event.explicit_destinations,
        ]
        plan = event.distribution_plan
        if plan:
            if not any(
                s.url == plan.source_url and s.published_at <= today for s in event.media_sources
            ):
                raise ValueError("Distribution plan source not yet published")
            for stage in plan.stages:
                locations.extend([stage.location, *stage.destinations])
        if event.incident_date > today or any(
            d.adcode not in cities or d != cities[d.adcode].location() for d in locations
        ):
            raise ValueError("Invalid event date or location in manual overrides / snapshot")
    reports: list[Report] = []
    status = state.meta.carried(now)
    if args.simulation:
        status = "simulation"
    elif replay or (not args.skip_llm and not args.dry_run):
        archive = (args.archive_dir or directory.parent / ".recordings/runs").resolve()
        record_dir = args.record or archive / now.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        reports, status = gather(
            state, cities, rules, now, args.lookback_hours, None if replay else record_dir, replay
        )
        state.meta.record(status, now)
    calibration = (
        CalibrationArtifact.model_validate_json(args.calibration.read_bytes())
        if args.calibration
        else None
    )
    forecast = Forecast(cities, freight, params, today, calibration=calibration)
    state.events = aggregate(
        state.events,
        [*reports, *overrides.add_events],
        overrides.suppress_event_ids,
        today,
        forecast.significant_today,
    )
    meta = MetaPayload(
        data_version=now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ"),
        updated_at_cst=now.astimezone(CST).strftime("%Y-%m-%d %H:%M"),
        anchor_date=today,
        active_event_count=len(state.events),
        pipeline_status=status,
        degraded_notice=NOTICES[status],
        calibration_status="calibrated" if calibration else "uncalibrated",
    )
    if not args.dry_run:
        out.parent.mkdir(parents=True, exist_ok=True)
        if not args.simulation:
            directory.parent.mkdir(parents=True, exist_ok=True)
    with (
        TemporaryDirectory(dir=None if args.dry_run else out.parent) as tmp,
        TemporaryDirectory(
            dir=None if args.dry_run or args.simulation else directory.parent
        ) as snapshot,
    ):
        emit(Path(tmp), meta, set(cities), state.events, forecast.compute(state.events))
        FileStore(Path(snapshot)).save(state)
        if not args.dry_run:
            install(Path(tmp), out)
            if not args.simulation:
                install(Path(snapshot), directory)
    return meta


def _load_records[T: BaseModel](path: Path, model: type[T]) -> list[T]:
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    if path.suffix.lower() == ".jsonl":
        return [model.model_validate_json(line) for line in raw.splitlines() if line.strip()]
    return TypeAdapter(list[model]).validate_json(raw)  # type: ignore[valid-type]


def calibrate_cmd(args: argparse.Namespace) -> str:
    from .model.calibration import fit_calibration, rolling_origin_evaluate

    cities, freight, params = reference(args.ref_dir.resolve())
    events = _load_records(args.events, ActiveEvent)
    inspections = _load_records(args.inspections, InspectionRecord)
    logistics = _load_records(args.logistics, LogisticsFlowRecord) if args.logistics else None
    metrics = rolling_origin_evaluate(
        events, inspections, cities, freight, params, logistics=logistics, folds=args.folds
    )
    artifact = fit_calibration(
        events,
        inspections,
        cities,
        freight,
        params,
        logistics=logistics,
        data_source_note=args.note,
    ).model_copy(update={"validation_summary": metrics})
    out: Path = args.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(artifact.model_dump_json(indent=2), encoding="utf-8")
    return json.dumps({k: v.model_dump() for k, v in metrics.items()}, indent=2)


def backtest_cmd(args: argparse.Namespace) -> str:
    from .model.calibration import rolling_origin_evaluate

    cities, freight, params = reference(args.ref_dir.resolve())
    events = _load_records(args.events, ActiveEvent)
    inspections = _load_records(args.inspections, InspectionRecord)
    logistics = _load_records(args.logistics, LogisticsFlowRecord) if args.logistics else None
    metrics = rolling_origin_evaluate(
        events, inspections, cities, freight, params, logistics=logistics, folds=args.folds
    )
    return json.dumps({k: v.model_dump() for k, v in metrics.items()}, indent=2)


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
