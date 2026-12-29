from datetime import date
from typing import Annotated, Literal, Self

from pydantic import Field, PositiveFloat, PositiveInt, model_validator

from .reference import FOODS, Adcode, Contract, Food, Text, Unit


class InspectionRecord(Contract):
    inspection_date: date
    adcode: Adcode
    food_category: Food
    sample_count: PositiveInt
    fail_count: int = Field(ge=0)
    source: Text | None = None

    @model_validator(mode="after")
    def bounded(self) -> Self:
        if self.fail_count > self.sample_count:
            raise ValueError("fail_count exceeds sample_count")
        return self


class LogisticsFlowRecord(Contract):
    origin_adcode: Adcode
    target_adcode: Adcode
    food_category: Food
    volume_tons: PositiveFloat
    mean_transit_days: PositiveFloat | None = None

    @model_validator(mode="after")
    def distinct_endpoints(self) -> Self:
        if self.origin_adcode == self.target_adcode:
            raise ValueError("origin_adcode and target_adcode must differ")
        return self


class BetaCalibratorParams(Contract):
    a: float = Field(default=1.0, ge=0)
    b: float = Field(default=1.0, ge=0)
    c: float = 0.0


class SeasonalHarmonic(Contract):
    sin1: float = 0.0
    cos1: float = 0.0


class BaselinePosterior(Contract):
    alpha: PositiveFloat
    beta: PositiveFloat

    @property
    def mean(self) -> float:
        return self.alpha / (self.alpha + self.beta)


class CategoryCalibration(Contract):
    national_rate: Unit
    province_strength: PositiveFloat
    city_strength: PositiveFloat
    event_hazard_scale: PositiveFloat = 1.0
    event_hazard_power: float = Field(default=1.0, gt=0, le=2.0)
    radius_scale: float = Field(default=1.0, ge=0.25, le=4.0)
    shelf_scale: float = Field(default=1.0, ge=0.25, le=4.0)
    seizure_scale: float = Field(default=1.0, ge=0.25, le=4.0)
    flow_radiation_mix: Unit = 0.0
    logistics_prior_tons: PositiveFloat = 500.0
    seasonal: SeasonalHarmonic = Field(default_factory=SeasonalHarmonic)
    beta_map: BetaCalibratorParams = Field(default_factory=BetaCalibratorParams)
    province_baselines: dict[str, BaselinePosterior] = Field(default_factory=dict)
    city_baselines: dict[Adcode, BaselinePosterior] = Field(default_factory=dict)


class EdgeCalibration(Contract):
    source: Adcode
    target: Adcode
    food_category: Food
    observed_tons: PositiveFloat
    mean_transit_days: PositiveFloat | None = None


class EvaluationMetrics(Contract):
    sample_total: int = Field(ge=0)
    fail_total: int = Field(ge=0)
    base_rate: Unit
    log_loss: float = Field(ge=0)
    brier_score: float = Field(ge=0)
    brier_skill_score: float
    reliability: float = Field(ge=0)
    resolution: float = Field(ge=0)
    uncertainty: float = Field(ge=0)
    ece: float = Field(ge=0)
    roc_auc: Unit | None = None
    pr_auc: Unit | None = None
    top_10pct_lift: float | None = Field(default=None, ge=0)


class CalibrationArtifact(Contract):
    schema_version: Literal["1.0"] = "1.0"
    fitted_at: date
    data_source_note: Text
    categories: dict[Food, CategoryCalibration]
    logistics_edges: list[EdgeCalibration] = Field(default_factory=list)
    outbound_overrides: dict[Food, dict[str, Annotated[float, Field(ge=0.5, le=1.6)]]] = Field(
        default_factory=dict
    )
    validation_summary: dict[str, EvaluationMetrics] = Field(default_factory=dict)

    @model_validator(mode="after")
    def complete(self) -> Self:
        if set(self.categories) != set(FOODS):
            raise ValueError("Incomplete food calibration table")
        return self
