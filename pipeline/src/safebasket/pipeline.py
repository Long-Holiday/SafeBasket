import argparse
import logging
import os
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from pydantic import TypeAdapter

from .contracts.board import DemoBoard, identifiable, is_producer
from .contracts.budget import Budget
from .contracts.event import (
    CST,
    Alert,
    Article,
    EventExtractor,
    Incident,
    Report,
    Source,
    batch_number,
    catalogue,
)
from .contracts.output import MetaPayload, Status
from .contracts.reference import NATION, City
from .contracts.tip import HealthTip
from .extract.answer import Answer
from .extract.board import Search, profile_companies, review_notice
from .extract.deepseek_client import DeepSeek, InvalidExtraction, Refused, Unavailable
from .extract.evidence import confirmed_no_distribution, relays_official_notice
from .extract.health_tip import discover
from .extract.prefilter import Rules, cluster, reviewable, usable
from .ingest.bing import Bing
from .ingest.deepseek_fetch import DeepSeekFetch
from .ingest.deepseek_search import DeepSeekSearch
from .ingest.google import Google, spans
from .ingest.literature import Literature
from .ingest.news import Reader, collect
from .model.evidence import as_of_events
from .model.risk_fusion import Forecast
from .publish.emitter import emit
from .recording import Recorder, Replay
from .reference import ROOT, reference
from .state.deduplicator import aggregate
from .state.repository import FileStore, Overrides, Snapshot

logger = logging.getLogger(__name__)


MAX_READS_PER_GROUP = 3


MAX_PENDING = 600


NOTICES: dict[Status, str | None] = {
    "healthy": None,
    "degraded_ingest": None,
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
    bulletins: list[Article] | None = None,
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
        notice: Article | None = None
        incidents: list[Incident] = []
        readable = invalid = refused = reviewed = False
        for position, original in enumerate(group[:MAX_READS_PER_GROUP]):
            candidates[position] = article = enrich(original)
            if not usable(article):
                continue
            readable = True
            if article.source.key in state.seen:
                continue
            if not notice and relays_official_notice(article):
                notice = article
            if not reviewable(article, city_names):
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
        if notice and bulletins is not None:
            bulletins.append(notice)
        for item in [*candidates, *group]:
            state.seen[item.source.key] = today + timedelta(days=60)
    return finish("degraded_ingest" if groups and not processed else status)


def survey(
    state: Snapshot,
    reports: list[Report],
    bulletins: list[Article],
    answer: Answer,
    search: Search,
    today: date,
) -> None:
    waiting = list(bulletins)
    try:
        while waiting:
            if notice := review_notice(answer, waiting[0]):
                state.add_notice(notice)
            waiting.pop(0)
        findings = [f for notice in state.notices for f in notice.findings]
        subjects = [s for event in [*state.events, *reports] for s in event.subjects]
        unexplained = [f.company for f in findings if not f.food]
        producers = [n for n in [*subjects, *(f.company for f in findings)] if is_producer(n)]
        names = filter(identifiable, [*unexplained, *producers])
        for profile in profile_companies(answer, search, names, state.profiles, today):
            state.add_profile(profile)
    except Unavailable as exc:
        logger.warning("Company survey interrupted: %s", exc)
        state.postpone(waiting)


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
    recorder = literature = search = None
    budget = Budget(allowance("MAX_DAILY_COST_CNY"), state.meta.estimated_cny)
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
            literature = Literature(client)
            windows = spans(now, hours)
            feeds = (google, bing, rules.queries, rules.backup, windows, hours)
            if record_dir:
                recorder = Recorder(record_dir)
                articles, failures = collect(*feeds, raw_dir=recorder.rss)
                recorder.start(now, state, len(rules.queries) * len(windows), failures, hours)
            else:
                articles, failures = collect(*feeds)
            search = DeepSeekSearch(client, os.environ["DEEPSEEK_API_KEY"], budget)
            fallback = DeepSeekFetch(client, os.environ["DEEPSEEK_API_KEY"], budget)
            reader = Reader(client, google, bing, fallback, recorder.page if recorder else None)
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
                budget,
                state.meta.tokens,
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
        bulletins: list[Article] = []
        reports, status = process(groups, state, extractor, enrich, now, locations, bulletins)
        if record_dir:
            (record_dir / "reports.json").write_bytes(TypeAdapter(list[Report]).dump_json(reports))
        if status == "healthy" and (failures or reader.failures >= 5):
            status = "degraded_ingest"
        if isinstance(extractor, DeepSeek):
            if literature and (
                tip := discover(extractor.answer, literature.search, state.tips, now)
            ):
                state.add_tip(tip)
            if search:
                survey(
                    state, reports, bulletins, extractor.answer, search, now.astimezone(CST).date()
                )
            state.meta.tokens = extractor.tokens
            state.meta.estimated_cny = budget.spent
        else:
            logger.info(
                "Replayed %s responses (%s recorded tokens)", extractor.calls, extractor.tokens
            )
    return reports, status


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
        sample = Path(__file__).with_name("health_tip.json").read_bytes()
        state.add_tip(HealthTip.model_validate_json(sample))
        demo = DemoBoard.model_validate_json(Path(__file__).with_name("board.json").read_bytes())
        demo.notice.source.published_at = today
        state.add_notice(demo.notice)
        state.add_profile(demo.profile)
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
    forecast = Forecast(cities, freight, params, today)
    state.events = aggregate(
        state.events,
        [*reports, *overrides.add_events],
        overrides.suppress_event_ids,
        today,
        forecast.significant_today,
    )
    visible = as_of_events(state.events, today)
    meta = MetaPayload(
        data_version=now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ"),
        updated_at_cst=now.astimezone(CST).strftime("%Y-%m-%d %H:%M"),
        anchor_date=today,
        active_event_count=len(visible),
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
        latest = state.tips[-1] if state.tips else None
        emit(
            Path(tmp),
            meta,
            cities,
            visible,
            forecast.compute(visible),
            latest,
            state.notices,
            state.profiles,
        )
        FileStore(Path(snapshot)).save(state)
        if not args.dry_run:
            install(Path(tmp), out)
            if not args.simulation:
                install(Path(snapshot), directory)
    return meta
