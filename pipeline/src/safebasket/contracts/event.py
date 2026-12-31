import hashlib
import math
import re
from collections.abc import Iterable, Mapping
from datetime import date, timedelta, timezone
from typing import Annotated, Literal, Protocol, Self, get_args
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import (
    AfterValidator,
    AwareDatetime,
    Field,
    HttpUrl,
    StrictBool,
    StrictInt,
    model_validator,
)

from .reference import NATION, Adcode, Contract, Level, Location, Storage, Text, Unit

CST = timezone(timedelta(hours=8))
MAX_TEXT_CHARS = 8000
BROAD_FOODS = frozenset(
    "食品 食材 食物 农产品 蔬菜 叶菜 果蔬 水果 肉 肉类 肉制品 水产 水产品 海鲜 冻品 生鲜 熟食 粮油 餐具 餐饮具".split()
)


def batch_number(text: str) -> str | None:
    matches = set(
        re.findall(
            r"(?:批次号|批号|批次[:：])\s*[为是:：]?\s*([A-Z0-9][A-Z0-9_-]{2,})", text.upper()
        )
    )
    return matches.pop() if len(matches) == 1 else None


def clean_url(url: str) -> str:
    parsed = HttpUrl(url)
    if parsed.username or parsed.password:
        raise ValueError("Credentials not allowed in source link")
    parts = urlsplit(str(parsed))
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith(("utm_", "fbclid", "gclid"))
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


type Link = Annotated[str, AfterValidator(clean_url)]
Tier = Literal["small_under_100kg", "medium_100kg_to_10t", "large_10t_to_100t", "massive_over_100t"]
TIERS: dict[Tier, float] = dict(zip(get_args(Tier), (0.30, 0.55, 0.85, 1.15), strict=True))
UNKNOWN_VOLUME_TIERS: dict[Level, Tier] = {
    "L1": "small_under_100kg",
    "L2": "medium_100kg_to_10t",
    "L3": "large_10t_to_100t",
    "L4": "large_10t_to_100t",
}


class Source(Contract):
    media: Text
    url: Link
    published_at: date

    @property
    def key(self) -> str:
        return hashlib.sha256(self.url.encode()).hexdigest()

    @property
    def weight(self) -> float:
        if re.search("央视|新华社|新华网|人民网|市场监管总局|市监总局|人民日报", self.media):
            return 3.0
        if re.search(
            "省.*(日报|电视台|监管局)|市场监管局|财新|第一财经|南方日报|浙江日报|山西日报|黑龙江日报",
            self.media,
        ):
            return 1.8
        if re.search("自媒体|公众号|头条号|百家号|未知|聚合", self.media):
            return 0.4
        return 1.0


class Article(Contract):
    title: Text
    source: Source
    timestamp: AwareDatetime
    snippet: str = Field(max_length=MAX_TEXT_CHARS)
    body: str = Field(default="", max_length=MAX_TEXT_CHARS)

    @property
    def evidence(self) -> str:
        return f"{self.title}\n{self.body or self.snippet}"


def specific(name: str) -> str:
    if name in BROAD_FOODS:
        raise ValueError("Broad category is not a specific food")
    return name


type FoodName = Annotated[
    str, Field(pattern=r"^[^\s、，,/;；()（）]{1,20}$"), AfterValidator(specific)
]


class Food(Contract):
    name: FoodName
    mention: Text
    storage: Storage


def merge_foods(foods: list[Food]) -> list[Food]:
    merged: dict[str, Food] = {}
    for food in foods:
        merged.setdefault(food.name, food)
    return list(merged.values())


class Finding(Contract):
    title_concise: Text
    foods: Annotated[list[Food], Field(min_length=1), AfterValidator(merge_foods)]
    subjects: list[Text] = []
    hazard_type: Text
    hazard_severity: StrictInt = Field(ge=1, le=5)
    supply_chain_level: Level
    plain_summary_for_elderly: Text

    @property
    def food_names(self) -> list[str]:
        return [food.name for food in self.foods]

    @property
    def undescribed_foods(self) -> list[str]:
        text = self.title_concise + self.plain_summary_for_elderly
        return [f.name for f in self.foods if f.name not in text and f.mention not in text]


class Incident(Finding):
    incident_date: date
    exposure_or_seizure_date: date | None
    is_seized_or_recalled: StrictBool
    origin_location: Location
    explicit_destinations: list[Location]
    involved_volume_kg: float | None = Field(ge=0)
    volume_tier: Tier
    confidence: Unit

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.is_seized_or_recalled and not self.exposure_or_seizure_date:
            raise ValueError("Missing seizure date")
        if self.exposure_or_seizure_date and self.exposure_or_seizure_date < self.incident_date:
            raise ValueError("Exposure before incident")
        if self.origin_location == NATION and self.supply_chain_level != "L4":
            raise ValueError("Nationwide incidents must use supply_chain_level L4")
        return self

    @property
    def goods_returned(self) -> bool:
        text = self.title_concise + self.plain_summary_for_elderly
        return bool(re.search("退回|退运|退货|转内销|拒绝入境", text))

    @property
    def storages(self) -> set[Storage]:
        return {food.storage for food in self.foods}


class Alert(Incident):
    is_valid_food_safety_alert: Literal[True]
    event_type: Literal["active_incident"]
    reject_reason: None = None
    frozen_distribution_newly_confirmed: StrictBool = False
    is_export_return: StrictBool = False
    other_findings: list[Finding] = []

    @model_validator(mode="after")
    def findings_describe_their_own_foods(self) -> Self:
        if self.is_export_return and (
            self.origin_location != NATION or self.supply_chain_level != "L4"
        ):
            raise ValueError("Export-return alerts must target nationwide (100000) at L4")
        findings: list[Finding] = [self, *self.other_findings]
        names = [name for finding in findings for name in finding.undescribed_foods]
        if self.other_findings and names:
            raise ValueError(f"Foods missing from the title or summary of their finding: {names}")
        return self


class Rejected(Contract):
    is_valid_food_safety_alert: Literal[False]
    event_type: Literal[
        "rumor_debunk",
        "science_popularization",
        "historical_review",
        "policy_announcement",
        "irrelevant",
    ]
    reject_reason: Text


class ReleaseWindow(Contract):
    first: date
    last: date

    @model_validator(mode="after")
    def bounded(self) -> Self:
        if not 0 <= (self.last - self.first).days < 366:
            raise ValueError("Release window must span 1 to 366 days")
        return self

    @property
    def days(self) -> int:
        return (self.last - self.first).days + 1


class ProcessingStage(Contract):
    location: Location
    output: Food
    release: ReleaseWindow
    fraction: float = Field(gt=0, le=1, strict=True)
    level: Level
    destinations: list[Location] = Field(default_factory=list)


class DistributionPlan(Contract):
    source_url: Link
    release: ReleaseWindow
    stages: list[ProcessingStage] = Field(default_factory=list, max_length=8)

    @property
    def last_release(self) -> date:
        return self.stages[-1].release.last if self.stages else self.release.last


class Report(Incident):
    media_sources: list[Source] = Field(min_length=1)
    distribution_plan: DistributionPlan | None = None
    confirmed_no_distribution: StrictBool = False
    destination_control_sources: dict[Adcode, Link] = Field(default_factory=dict)
    batch_id: Text | None = None

    @property
    def released_foods(self) -> list[Food]:
        if not self.distribution_plan:
            return self.foods
        return [*self.foods, *(s.output for s in self.distribution_plan.stages)]

    @property
    def release_start(self) -> date:
        return (
            self.distribution_plan.release.first if self.distribution_plan else self.incident_date
        )

    def control_date(self, target: str | None) -> date | None:
        if target != self.origin_location.adcode and any(
            d.adcode == target for d in self.explicit_destinations
        ):
            url = self.destination_control_sources.get(target) if target else None
            return next((s.published_at for s in self.media_sources if s.url == url), None)
        return self.exposure_or_seizure_date if self.is_seized_or_recalled else None

    @model_validator(mode="after")
    def distribution_consistent(self) -> Self:
        if self.confirmed_no_distribution and (
            not self.is_seized_or_recalled or self.explicit_destinations
        ):
            raise ValueError("Non-distribution requires control without confirmed destinations")
        destinations = {d.adcode for d in self.explicit_destinations} - {
            self.origin_location.adcode
        }
        plan = self.distribution_plan
        if plan:
            if self.confirmed_no_distribution or not any(
                s.url == plan.source_url and s.published_at >= plan.last_release
                for s in self.media_sources
            ):
                raise ValueError("Distribution plan requires dated evidence of actual releases")
            if plan.stages and len(self.foods) != 1:
                raise ValueError("Processing requires a single input food")
            upstream = [self.origin_location, *self.explicit_destinations]
            names = set(self.food_names)
            last = plan.release.last
            for stage in plan.stages:
                if stage.location not in upstream or stage.release.first < last:
                    raise ValueError("Processing must follow a documented upstream delivery")
                if stage.output.name in names or (stage.destinations and stage.level == "L1"):
                    raise ValueError(
                        "Processing requires a distinct product and valid distribution level"
                    )
                names.add(stage.output.name)
                upstream = [stage.location, *stage.destinations]
                last = stage.release.last
        for code, url in self.destination_control_sources.items():
            if code not in destinations or not any(
                s.url == url and s.published_at >= self.incident_date for s in self.media_sources
            ):
                raise ValueError("Destination control requires a named city and dated source")
        return self


class ActiveEvent(Report):
    event_id: str = Field(pattern=r"^evt_[0-9]{8}_[0-9]{6}_[a-f0-9]{12}$")
    weighted_score: float = Field(gt=0)
    scale: float = Field(gt=0, le=1.35)


class EventExtractor(Protocol):
    def extract(
        self, article: Article, today: date, known: Mapping[str, Storage]
    ) -> list[Incident]: ...


def catalogue(incidents: Iterable[Incident]) -> dict[str, Storage]:
    return {food.name: food.storage for incident in incidents for food in incident.foods}


def tier_scale(volume_tier: Tier, level: Level) -> float:
    return max(TIERS[volume_tier], TIERS[UNKNOWN_VOLUME_TIERS[level]])


def volume_scale(involved_volume_kg: float | None, volume_tier: Tier, level: Level) -> float:
    if involved_volume_kg is not None:
        return min(1.25, max(0.30, math.log10(involved_volume_kg + 10.0) / 5.0))
    return tier_scale(volume_tier, level)


def resonance_scale(
    media_sources: Iterable[Source],
    involved_volume_kg: float | None,
    volume_tier: Tier,
    level: Level,
) -> tuple[float, float]:
    sources = {s.key: s for s in media_sources}
    weighted = round(sum({s.media: s.weight for s in sources.values()}.values()), 3)
    resonance = min(math.log1p(weighted) / math.log(26), 1.2)
    if involved_volume_kg is not None:
        scale = (
            0.7 * min(1.35, max(0.25, math.log10(involved_volume_kg + 10) / 5)) + 0.3 * resonance
        )
    else:
        scale = 0.45 * tier_scale(volume_tier, level) + 0.55 * resonance
    return weighted, scale


def activate(r: Report, previous: ActiveEvent | None = None) -> ActiveEvent:
    origin = r.origin_location.adcode
    identity = "|".join(
        (origin, str(r.incident_date), r.food_names[0], r.hazard_type, r.title_concise)
    )
    if r.batch_id:
        identity += "|" + r.batch_id
    digest = hashlib.sha256(identity.encode()).hexdigest()[:12]
    event_id = previous.event_id if previous else f"evt_{r.incident_date:%Y%m%d}_{origin}_{digest}"
    reports: list[Report] = [previous, r] if previous else [r]
    sources = {s.key: s for report in reports for s in report.media_sources}
    volume = max(
        (x.involved_volume_kg for x in reports if x.involved_volume_kg is not None), default=None
    )
    tier = max((x.volume_tier for x in reports), key=lambda t: TIERS[t])
    destinations = {
        d.adcode: d for x in reports for d in x.explicit_destinations if d.adcode != origin
    }
    published = {s.url: s.published_at for s in sources.values()}
    plan = max(
        (x.distribution_plan for x in reports if x.distribution_plan),
        key=lambda p: published[p.source_url],
        default=None,
    )
    controls: dict[str, str] = {}
    for report in reports:
        for code, url in report.destination_control_sources.items():
            if code not in controls or published[url] < published[controls[code]]:
                controls[code] = url
    level = max(x.supply_chain_level for x in reports)
    if destinations and level == "L1":
        level = "L2"
    weighted, scale = resonance_scale(sources.values(), volume, tier, level)
    seizure = min(
        (
            x.exposure_or_seizure_date
            for x in reports
            if x.is_seized_or_recalled and x.exposure_or_seizure_date
        ),
        default=None,
    )
    primary = max(
        reports, key=lambda x: (x.confidence, max(s.published_at for s in x.media_sources))
    )
    return ActiveEvent.model_validate(
        {
            **primary.model_dump(),
            "event_id": event_id,
            "scale": scale,
            "weighted_score": weighted,
            "media_sources": [sources[k] for k in sorted(sources)],
            "involved_volume_kg": volume,
            "volume_tier": tier,
            "incident_date": min(x.incident_date for x in reports),
            "exposure_or_seizure_date": seizure or primary.exposure_or_seizure_date,
            "is_seized_or_recalled": bool(seizure),
            "confirmed_no_distribution": all(x.confirmed_no_distribution for x in reports),
            "batch_id": r.batch_id or (previous.batch_id if previous else None),
            "explicit_destinations": [destinations[k] for k in sorted(destinations)],
            "destination_control_sources": controls,
            "distribution_plan": plan,
            "foods": [food for x in reports for food in x.foods],
            "subjects": list(dict.fromkeys(s for x in reports for s in x.subjects)),
            "hazard_severity": max(x.hazard_severity for x in reports),
            "supply_chain_level": level,
        }
    )
