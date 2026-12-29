import hashlib
import math
import re
from collections.abc import Iterable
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

from .reference import Contract, Food, Level, Location, Text, Unit

CST = timezone(timedelta(hours=8))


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
    snippet: str = Field(max_length=1800)
    body: str = Field(default="", max_length=1800)

    @property
    def evidence(self) -> str:
        return f"{self.title}\n{self.body or self.snippet}"


class Incident(Contract):
    title_concise: Text
    incident_date: date
    exposure_or_seizure_date: date | None
    is_seized_or_recalled: StrictBool
    food_categories: list[Food] = Field(min_length=1, max_length=5)
    specific_foods: list[Text]
    hazard_type: Text
    hazard_severity: StrictInt = Field(ge=1, le=5)
    supply_chain_level: Level
    origin_location: Location
    explicit_destinations: list[Location]
    involved_volume_kg: float | None = Field(ge=0)
    volume_tier: Tier
    plain_summary_for_elderly: Text
    confidence: Unit

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.is_seized_or_recalled and not self.exposure_or_seizure_date:
            raise ValueError("Missing seizure date")
        if self.exposure_or_seizure_date and self.exposure_or_seizure_date < self.incident_date:
            raise ValueError("Exposure before incident")
        if len(set(self.food_categories)) != len(self.food_categories):
            raise ValueError("Duplicate category")
        return self


class Alert(Incident):
    is_valid_food_safety_alert: Literal[True]
    event_type: Literal["active_incident"]
    reject_reason: None = None
    frozen_distribution_newly_confirmed: StrictBool = False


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


class Report(Incident):
    media_sources: list[Source] = Field(min_length=1)
    confirmed_no_distribution: StrictBool = False
    batch_id: Text | None = None

    @model_validator(mode="after")
    def distribution_consistent(self) -> Self:
        if self.confirmed_no_distribution and (
            not self.is_seized_or_recalled or self.explicit_destinations
        ):
            raise ValueError("Non-distribution requires control without confirmed destinations")
        return self


class ActiveEvent(Report):
    event_id: str = Field(pattern=r"^evt_[0-9]{8}_[0-9]{6}_[a-f0-9]{12}$")
    weighted_score: float = Field(gt=0)
    scale: float = Field(gt=0, le=1.35)


class EventExtractor(Protocol):
    def extract(self, article: Article, today: date) -> Incident | None: ...


def resonance_scale(
    media_sources: Iterable[Source], involved_volume_kg: float | None, volume_tier: Tier
) -> tuple[float, float]:
    sources = {s.key: s for s in media_sources}
    weighted = round(sum({s.media: s.weight for s in sources.values()}.values()), 3)
    resonance = min(math.log1p(weighted) / math.log(26), 1.2)
    if involved_volume_kg is not None:
        scale = (
            0.7 * min(1.35, max(0.25, math.log10(involved_volume_kg + 10) / 5)) + 0.3 * resonance
        )
    else:
        scale = 0.45 * TIERS[volume_tier] + 0.55 * resonance
    return weighted, scale
