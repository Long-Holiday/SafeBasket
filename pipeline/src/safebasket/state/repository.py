from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Protocol

from pydantic import AwareDatetime, Field, TypeAdapter

from safebasket.contracts.event import CST, ActiveEvent, Article, Report
from safebasket.contracts.output import Status
from safebasket.contracts.reference import Contract
from safebasket.contracts.tip import HealthTip

HEALTHY_FOR = timedelta(hours=24)
MAX_TIPS = 120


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

    def add_tip(self, tip: HealthTip) -> None:
        self.tips = [*self.tips, tip][-MAX_TIPS:]

    def roll(self, now: datetime) -> None:
        today = now.astimezone(CST).date()
        self.seen = {k: v for k, v in self.seen.items() if v >= today}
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
        pending, tips = self.path / "pending.json", self.path / "health_tips.json"
        return Snapshot(
            events=TypeAdapter(list[ActiveEvent]).validate_json(
                (self.path / "events_active.json").read_bytes()
            ),
            seen=TypeAdapter(Seen).validate_json((self.path / "url_seen.json").read_bytes()),
            meta=RunMeta.model_validate_json((self.path / "run_meta.json").read_bytes()),
            pending=TypeAdapter(list[Article]).validate_json(pending.read_bytes())
            if pending.exists()
            else [],
            tips=TypeAdapter(list[HealthTip]).validate_json(tips.read_bytes())
            if tips.exists()
            else [],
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
