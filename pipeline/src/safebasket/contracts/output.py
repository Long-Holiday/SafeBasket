from datetime import date, timedelta
from typing import Annotated, Literal, Self

from pydantic import Field, PlainSerializer, model_validator

from .event import ActiveEvent, FoodName, ReleaseWindow, Source
from .reference import Adcode, Contract, Level, Text, Unit

type Score = Annotated[int, Field(ge=0, le=100, strict=True)]
type Scores = Annotated[list[Score], Field(min_length=29, max_length=29)]
Band = Literal["low", "medium", "high"]
Status = Literal["healthy", "degraded_ingest", "degraded_llm", "simulation"]
TODAY = 14


class Version(Contract):
    schema_version: Literal["2.0"] = "2.0"
    data_version: Text
    anchor_date: date


class MetaPayload(Version):
    updated_at_cst: str
    active_event_count: int = Field(ge=0)
    pipeline_status: Status
    degraded_notice: str | None
    calibration_status: Literal["uncalibrated", "calibrated"] = "uncalibrated"


class CitySummary(Contract):
    name: Text
    province: Text
    today_max_score: Score
    peak_7d_score: Score
    top_food: FoodName | None
    level: Band


class SummaryPayload(Version):
    cities: dict[Adcode, CitySummary] = Field(min_length=340, max_length=340)


Relation = Literal["local", "explicit_destination", "inferred"]
type TransitDays = Annotated[
    float, Field(ge=0), PlainSerializer(lambda days: round(days, 2), when_used="json")
]


class Propagation(Contract):
    target_adcode: Adcode | None = Field(default=None, exclude=True)
    redistribution_share: Unit = Field(default=0.0, exclude=True)
    relation: Relation
    path_cities: list[Text] = Field(min_length=1)
    estimated_transit_days: TransitDays
    transfer_weight: Annotated[
        Unit, PlainSerializer(lambda weight: round(weight, 4), when_used="json")
    ]


class Exposure(Propagation):
    control_date: date | None
    release: ReleaseWindow | None
    processing_stage: int = Field(ge=0)


class Resonance(Contract):
    article_count: int = Field(ge=1)
    weighted_score: float = Field(gt=0)
    top_sources: list[Source] = Field(min_length=1, max_length=3)


class EventBrief(Contract):
    title: Text
    origin_adcode: Adcode
    origin_city: Text
    supply_chain_level: Level
    hazard_severity: int = Field(ge=1, le=5)
    incident_date: date
    seizure_date: date | None
    is_seized: bool
    media_resonance: Resonance
    plain_summary: Text

    @classmethod
    def of(cls, event: ActiveEvent) -> "EventBrief":
        evidence = event.distribution_plan.source_url if event.distribution_plan else None
        sources = sorted(event.media_sources, key=lambda m: (m.url != evidence, -m.weight, m.url))
        return EventBrief(
            title=event.title_concise,
            origin_adcode=event.origin_location.adcode,
            origin_city=event.origin_location.city,
            supply_chain_level=event.supply_chain_level,
            hazard_severity=event.hazard_severity,
            incident_date=event.incident_date,
            seizure_date=event.exposure_or_seizure_date if event.is_seized_or_recalled else None,
            is_seized=event.is_seized_or_recalled,
            media_resonance=Resonance(
                article_count=len(sources),
                weighted_score=event.weighted_score,
                top_sources=sources[:3],
            ),
            plain_summary=event.plain_summary_for_elderly,
        )


class Trace(EventBrief):
    propagation: Propagation
    propagation_by_food: dict[FoodName, Exposure]


class Reach(Contract):
    adcode: Adcode
    peak_score: Score
    relation: Relation
    estimated_transit_days: TransitDays


class EventDigest(EventBrief):
    event_id: Text
    foods: list[FoodName] = Field(min_length=1)
    is_contained: bool
    reach: list[Reach]


class EventsPayload(Version):
    events: list[EventDigest]


class TimelinePayload(Version):
    dates: list[date] = Field(min_length=29, max_length=29)
    scores: dict[FoodName, dict[Adcode, Scores]]


class Contribution(Contract):
    event_id: Text
    contribution_score: Score
    share_pct: Score
    mostly_residual: bool
    reason: Text


class Series(Contract):
    today_score: Score
    trend_7d: Literal["rising", "stable", "falling"]
    scores: Scores
    point_explanations: dict[int, list[Contribution]]
    calibrated_fail_prob: Unit | None = None
    baseline_fail_prob: Unit | None = None
    fail_prob_ci90: tuple[Unit, Unit] | None = None
    risk_ratio: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.today_score != self.scores[TODAY]:
            raise ValueError("Inconsistent today score")
        for index, points in self.point_explanations.items():
            if not 0 <= index < 29 or sum(p.share_pct for p in points) != 100:
                raise ValueError("Invalid contribution breakdown")
        calibrated = (
            self.calibrated_fail_prob,
            self.baseline_fail_prob,
            self.fail_prob_ci90,
            self.risk_ratio,
        )
        if any(v is not None for v in calibrated) and any(v is None for v in calibrated):
            raise ValueError("Incomplete calibrated risk fields")
        if self.fail_prob_ci90 is not None and self.fail_prob_ci90[0] > self.fail_prob_ci90[1]:
            raise ValueError("Invalid fail_prob_ci90 interval")
        return self


class Advice(Contract):
    overall_level: Band
    headline: Text
    avoid_foods: list[FoodName]
    caution_foods: list[FoodName]
    low_signal_foods: list[FoodName]


class CityRiskPayload(Version):
    adcode: Adcode
    city_name: Text
    province_name: Text
    dates: list[date]
    today_index: Literal[14] = 14
    daily_advice: Advice
    events: dict[str, Trace]
    series: dict[FoodName, Series]

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.dates != [self.anchor_date + timedelta(days=i) for i in range(-14, 15)]:
            raise ValueError("Invalid timeline")
        advice = self.daily_advice
        if advice.avoid_foods + advice.caution_foods + advice.low_signal_foods != list(self.series):
            raise ValueError("Advice must cover every food in descending risk order")
        for food, series in self.series.items():
            for points in series.point_explanations.values():
                for point in points:
                    if (
                        point.event_id not in self.events
                        or food not in self.events[point.event_id].propagation_by_food
                    ):
                        raise ValueError("Dangling event reference")
        return self
