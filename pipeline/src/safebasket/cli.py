import argparse
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import networkx as nx
import yaml
from googlenewsdecoder import GoogleDecoder
from openai import OpenAI
from pydantic import TypeAdapter

from .contracts.event import CST, Alert, Article, EventExtractor, Incident, Report, Source
from .contracts.output import MetaPayload, Status
from .contracts.reference import City, Edge, Parameters
from .extract.deepseek_client import DeepSeek, InvalidExtraction, Unavailable
from .extract.prefilter import Rules, cluster, usable
from .ingest.news import Reader, collect
from .model.risk_fusion import Forecast
from .publish.emitter import emit
from .state.deduplicator import aggregate
from .state.repository import FileStore, Overrides, Snapshot

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[3]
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
) -> tuple[list[Report], Status]:
    reports: list[Report] = []
    status: Status = "healthy"
    processed = 0
    state.pending = []
    today = now.astimezone(CST).date()
    for index, group in enumerate(groups):
        article = enrich(group[0])
        sources = [article.source, *(a.source for a in group[1:])]
        if not usable(article):
            article = next((a for a in group[1:] if usable(a)), article)
        if not usable(article):
            continue
        processed += 1
        try:
            result = None if article.source.key in state.seen else extractor.extract(article, today)
        except Unavailable as exc:
            logger.warning("Extraction interrupted: %s", exc)
            state.pending = [a for g in groups[index:] for a in g][:600]
            return reports, "degraded_llm"
        except InvalidExtraction:
            status = "degraded_llm"
            result = None
        if result:
            reports.append(Report(**result.model_dump(), media_sources=sources))
        for item in [article, *group]:
            state.seen[item.source.key] = today + timedelta(days=60)
    return reports, "degraded_ingest" if groups and not processed else status


def gather(
    state: Snapshot, cities: dict[str, City], rules: Rules, now: datetime, hours: int | None
) -> tuple[list[Report], Status]:
    key = os.getenv("DEEPSEEK_API_KEY")
    if not key:
        logger.warning("DEEPSEEK_API_KEY not configured, recomputing only")
        return [], "degraded_llm"
    last = state.meta.last_success
    hours = hours or (48 if last and now - last > timedelta(hours=12) else 24)
    with httpx.Client(timeout=8, headers={"User-Agent": "SafeBasket/0.1"}) as client:
        articles, failures = collect(client, rules.queries, hours)
        groups = cluster(
            state.pending + articles,
            set(state.seen),
            rules,
            now,
            tuple(c.short for c in cities.values()),
        )
        logger.info(
            "RSS: %s articles, %s clusters, %s failed groups", len(articles), len(groups), failures
        )
        with (
            GoogleDecoder(timeout=8) as decoder,
            OpenAI(
                api_key=key, base_url="https://api.deepseek.com", timeout=25, max_retries=0
            ) as api,
        ):
            extractor = DeepSeek(
                api,
                cities,
                os.getenv("DEEPSEEK_MODEL") or "deepseek-flash",
                int(os.getenv("MAX_LLM_CALLS_PER_RUN", "40")),
                float(os.getenv("MAX_DAILY_COST_CNY", "2.0")),
                state.meta.tokens,
                state.meta.estimated_cny,
            )
            reader = Reader(client, decoder)
            reports, status = process(groups, state, extractor, reader.enrich, now)
            if status == "healthy" and (failures or reader.failures >= 5):
                status = "degraded_ingest"
            state.meta.tokens = extractor.tokens
            state.meta.estimated_cny = extractor.spent
    return reports, status


def reference(path: Path) -> tuple[dict[str, City], list[Edge], Parameters]:
    rows = TypeAdapter(list[City]).validate_json((path / "cities_340.json").read_bytes())
    cities = {c.adcode: c for c in rows}
    if len(cities) != 340 or len(rows) != 340:
        raise ValueError("Expected 340 distinct cities")
    edges = TypeAdapter(list[Edge]).validate_json((path / "cold_chain_graph.json").read_bytes())
    graph = nx.DiGraph((e.source, e.target) for e in edges)
    if (
        set(graph) != set(cities)
        or len(edges) != graph.size()
        or not nx.is_strongly_connected(graph)
    ):
        raise ValueError("Inconsistent or disconnected cold chain graph")
    params = Parameters.model_validate(yaml.safe_load((path / "food_params.yaml").read_bytes()))
    return cities, edges, params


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
    ref, directory = args.ref_dir.resolve(), args.state_dir.resolve()
    default_out = ROOT / ("dist/demo" if args.simulation else "web/public/data")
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
    cities, edges, params = reference(ref)
    today = now.astimezone(CST).date()
    state = Snapshot() if args.simulation else FileStore(directory).load()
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
    for event in [*state.events, *overrides.add_events]:
        if event.incident_date > today or any(
            d.adcode not in cities or d != cities[d.adcode].location()
            for d in [event.origin_location, *event.explicit_destinations]
        ):
            raise ValueError("Invalid event date or location in manual overrides / snapshot")
    reports: list[Report] = []
    status: Status = "degraded_llm"
    if args.simulation:
        status = "simulation"
    elif not args.skip_llm and not args.dry_run:
        reports, status = gather(state, cities, rules, now, args.lookback_hours)
    if status == "healthy":
        state.meta.last_success = now
        state.meta.failures = 0
    elif not args.skip_llm:
        state.meta.failures += 1
    forecast = Forecast(cities, edges, params, today)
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
        emit(Path(tmp), meta, set(cities), forecast.compute(state.events))
        FileStore(Path(snapshot)).save(state)
        if not args.dry_run:
            install(Path(tmp), out)
            if not args.simulation:
                install(Path(snapshot), directory)
    return meta


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="safebasket")
    command = cli.add_subparsers(required=True).add_parser("run")
    command.add_argument("--ref-dir", type=Path, default=ROOT / "data_ref")
    command.add_argument("--state-dir", type=Path, default=ROOT / ".state")
    command.add_argument("--out-dir", type=Path)
    command.add_argument("--lookback-hours", type=int, choices=(24, 48))
    command.add_argument("--skip-llm", action="store_true", help="Offline recomputation")
    command.add_argument("--dry-run", action="store_true", help="Offline validation without writes")
    command.add_argument(
        "--simulation",
        action="store_true",
        help="Offline with simulation banner; use isolated state/output",
    )
    return cli


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    print(run(parser().parse_args(), datetime.now(UTC)).model_dump_json())
