from datetime import date, timedelta
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from .event import Source
from .reference import FOODS, Adcode, Contract, Food, Level, Text, Unit

type Score = Annotated[int, Field(ge=0, le=100, strict=True)]
Band = Literal["low", "medium", "high"]
Status = Literal["healthy", "degraded_ingest", "degraded_llm", "simulation"]
TODAY = 14


class Version(Contract):
    schema_version: Literal["1.0"] = "1.0"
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
    top_category: Food
    level: Band


class SummaryPayload(Version):
    cities: dict[Adcode, CitySummary] = Field(min_length=340, max_length=340)


class Propagation(Contract):
    relation: Literal["local", "explicit_destination", "inferred"]
    path_cities: list[Text] = Field(min_length=1)
    estimated_transit_days: float = Field(ge=0)
    transfer_weight: Unit


class Resonance(Contract):
    article_count: int = Field(ge=1)
    weighted_score: float = Field(gt=0)
    top_sources: list[Source] = Field(min_length=1, max_length=3)


class Trace(Contract):
    title: Text
    origin_adcode: Adcode
    origin_city: Text
    supply_chain_level: Level
    hazard_severity: int = Field(ge=1, le=5)
    incident_date: date
    seizure_date: date | None
    is_seized: bool
    propagation: Propagation
    propagation_by_category: dict[Food, Propagation]
    media_resonance: Resonance
    plain_summary: Text


class Contribution(Contract):
    event_id: Text
    contribution_score: Score
    share_pct: Score
    reason: Text


class Series(Contract):
    label: Text
    today_score: Score
    trend_7d: Literal["rising", "stable", "falling"]
    scores: list[Score] = Field(min_length=29, max_length=29)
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
    avoid_categories: list[Food]
    caution_categories: list[Food]
    safe_categories: list[Food]


class CityRiskPayload(Version):
    adcode: Adcode
    city_name: Text
    province_name: Text
    dates: list[date]
    today_index: Literal[14] = 14
    daily_advice: Advice
    events: dict[str, Trace]
    series: dict[Food, Series]

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.dates != [self.anchor_date + timedelta(days=i) for i in range(-14, 15)]:
            raise ValueError("Invalid timeline")
        advice = self.daily_advice
        if sorted(
            advice.safe_categories + advice.caution_categories + advice.avoid_categories
        ) != sorted(FOODS) or set(self.series) != set(FOODS):
            raise ValueError("Invalid food coverage")
        for food, series in self.series.items():
            for points in series.point_explanations.values():
                for point in points:
                    if (
                        point.event_id not in self.events
                        or food not in self.events[point.event_id].propagation_by_category
                    ):
                        raise ValueError("Dangling event reference")
        return self
