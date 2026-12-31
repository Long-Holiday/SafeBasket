from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Protocol

from pydantic import AwareDatetime, Field, TypeAdapter

from safebasket.contracts.board import CompanyProfile, OfficialNotice
from safebasket.contracts.event import CST, ActiveEvent, Article, Report
from safebasket.contracts.output import Status
from safebasket.contracts.reference import Contract
from safebasket.contracts.tip import HealthTip

HEALTHY_FOR = timedelta(hours=24)
MAX_TIPS = 120
NOTICE_LIFETIME = timedelta(days=30)


class RunMeta(Contract):
    status: Status = "degraded_llm"
    last_success: AwareDatetime | None = None
    budget_date: date | None = None
    tokens: int = Field(default=0, ge=0)
    estimated_cny: float = Field(default=0, ge=0)
    failures: int = Field(default=0, ge=0)

    def record(self, status: Status, now: datetime) -> None:
        self.status = status
        if status == "healthy":
            self.last_success = now
            self.failures = 0
        else:
            self.failures += 1

    def carried(self, now: datetime) -> Status:
        fresh = self.last_success is not None and now - self.last_success <= HEALTHY_FOR
        return "degraded_llm" if self.status == "healthy" and not fresh else self.status


class Overrides(Contract):
    suppress_event_ids: set[str]
    add_events: list[Report]


Seen = dict[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")], date]


class Snapshot(Contract):
    events: list[ActiveEvent] = []
    seen: Seen = {}
    meta: RunMeta = RunMeta()
    pending: list[Article] = []
    tips: list[HealthTip] = []
    notices: list[OfficialNotice] = []
    profiles: list[CompanyProfile] = []

    def add_tip(self, tip: HealthTip) -> None:
        self.tips = [*self.tips, tip][-MAX_TIPS:]

    def add_notice(self, notice: OfficialNotice) -> None:
        names = {finding.company for finding in notice.findings}
        for known in self.notices:
            shared = names & {finding.company for finding in known.findings}
            if 2 * len(shared) >= min(len(names), len(known.findings)):
                return
        self.notices = [*self.notices, notice]

    def add_profile(self, profile: CompanyProfile) -> None:
        self.profiles = [*(p for p in self.profiles if p.name != profile.name), profile]

    def postpone(self, articles: list[Article]) -> None:
        self.pending = [*self.pending, *articles]
        for article in articles:
            self.seen.pop(article.source.key, None)

    def roll(self, now: datetime) -> None:
        today = now.astimezone(CST).date()
        self.seen = {k: v for k, v in self.seen.items() if v >= today}
        self.notices = [n for n in self.notices if today - n.source.published_at <= NOTICE_LIFETIME]
        self.profiles = [p for p in self.profiles if p.is_fresh(today)]
        if self.meta.budget_date != today:
            self.meta.budget_date = today
            self.meta.tokens = 0
            self.meta.estimated_cny = 0


class StateStore(Protocol):
    def load(self) -> Snapshot: ...
    def save(self, snapshot: Snapshot) -> None: ...


class FileStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> Snapshot:
        if not self.path.exists() or not any(self.path.iterdir()):
            return Snapshot()

        def optional[T](name: str, model: type[T]) -> list[T]:
            path = self.path / name
            adapter: TypeAdapter[list[T]] = TypeAdapter(list[model])  # type: ignore[valid-type]
            return adapter.validate_json(path.read_bytes()) if path.exists() else []

        return Snapshot(
            events=TypeAdapter(list[ActiveEvent]).validate_json(
                (self.path / "events_active.json").read_bytes()
            ),
            seen=TypeAdapter(Seen).validate_json((self.path / "url_seen.json").read_bytes()),
            meta=RunMeta.model_validate_json((self.path / "run_meta.json").read_bytes()),
            pending=optional("pending.json", Article),
            tips=optional("health_tips.json", HealthTip),
            notices=optional("notices.json", OfficialNotice),
            profiles=optional("companies.json", CompanyProfile),
        )

    def save(self, snapshot: Snapshot) -> None:
        (self.path / "events_active.json").write_bytes(
            TypeAdapter(list[ActiveEvent]).dump_json(snapshot.events)
        )
        (self.path / "url_seen.json").write_bytes(TypeAdapter(Seen).dump_json(snapshot.seen))
        (self.path / "run_meta.json").write_text(snapshot.meta.model_dump_json(), encoding="utf-8")
        (self.path / "pending.json").write_bytes(
            TypeAdapter(list[Article]).dump_json(snapshot.pending)
        )
        (self.path / "health_tips.json").write_bytes(
            TypeAdapter(list[HealthTip]).dump_json(snapshot.tips)
        )
        (self.path / "notices.json").write_bytes(
            TypeAdapter(list[OfficialNotice]).dump_json(snapshot.notices)
        )
        (self.path / "companies.json").write_bytes(
            TypeAdapter(list[CompanyProfile]).dump_json(snapshot.profiles)
        )
