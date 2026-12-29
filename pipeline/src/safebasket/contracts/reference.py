from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt, model_validator

type Adcode = Annotated[str, Field(pattern=r"^[1-9][0-9]{5}$")]
type Unit = Annotated[float, Field(ge=0, le=1)]
type Text = Annotated[str, Field(min_length=1, max_length=500)]
Food = Literal["fresh_pork", "frozen_pork", "leafy_veg", "storable_produce", "aquatic"]
Level = Literal["L1", "L2", "L3", "L4"]
FOODS: tuple[Food, ...] = get_args(Food)
LEVELS = get_args(Level)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Location(Contract):
    province: Text
    city: Text
    adcode: Adcode


class City(Location):
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    population: PositiveInt | None
    hub: bool
    pinyin: Text
    counties: tuple[Text, ...] = ()

    @property
    def short(self) -> str:
        return self.city.removesuffix("市")

    def location(self) -> Location:
        return Location(province=self.province, city=self.city, adcode=self.adcode)


class Edge(Contract):
    source: Adcode
    target: Adcode
    km: PositiveFloat
    days: PositiveFloat


class Diffusion(Contract):
    max_hops: int | None = Field(ge=0)
    max_km: PositiveFloat | Literal[0] | None
    diffusion_gain: Unit
    dist_lag_days: PositiveFloat
    explicit_floor: Unit
    explicit_gain: Unit
    cutoff: Unit


class Category(Contract):
    label: Text
    color: str
    cold_chain_radius_km: PositiveFloat
    local_retention: float = Field(default=0.35, ge=0.05, le=0.90)
    weibull_shape_beta: PositiveFloat
    weibull_scale_lambda_days: PositiveFloat
    hazard_align_multiplier: PositiveFloat
    seizure_half_life_days: dict[Level, PositiveFloat]
    seizure_residual_floor: dict[Level, Unit]


class Parameters(Contract):
    schema_version: Literal["1.0"]
    severity_base: dict[int, Unit]
    supply_levels: dict[Level, Diffusion]
    categories: dict[Food, Category]
    outbound: dict[Food, dict[str, Annotated[float, Field(ge=0.5, le=1.6)]]] = {}
    flow_origin_exp: float = Field(default=0.25, ge=0, le=2)
    flow_dest_exp: float = Field(default=0.50, ge=0, le=2)
    hub_capacity_boost: float = Field(default=0.50, ge=0, le=3)
    hub_transshipment: Unit = 0.85
    nonhub_transshipment: Unit = 0.50
    flow_radiation_mix: Unit = 0.0

    @model_validator(mode="after")
    def complete(self) -> Self:
        if set(self.severity_base) != set(range(1, 6)) or set(self.categories) != set(FOODS):
            raise ValueError("Incomplete food/severity table")
        if set(self.supply_levels) != set(LEVELS):
            raise ValueError("Missing supply level")
        for cfg in self.categories.values():
            if set(cfg.seizure_half_life_days) != set(LEVELS) or set(
                cfg.seizure_residual_floor
            ) != set(LEVELS):
                raise ValueError("Missing seizure parameters")
        return self
