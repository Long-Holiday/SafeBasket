from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt, model_validator

type Adcode = Annotated[str, Field(pattern=r"^[1-9][0-9]{5}$")]
type Unit = Annotated[float, Field(ge=0, le=1)]
type Text = Annotated[str, Field(min_length=1, max_length=500)]
Storage = Literal["chilled", "frozen", "perishable", "durable", "live", "ambient"]
Level = Literal["L1", "L2", "L3", "L4"]
STORAGES: tuple[Storage, ...] = get_args(Storage)
LEVELS = get_args(Level)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Location(Contract):
    province: Text
    city: Text
    adcode: Adcode


NATION = Location(province="全国", city="全国", adcode="100000")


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
    pre_exposure_days: float = Field(default=0.0, ge=0, le=14)


class StorageParams(Contract):
    cold_chain_radius_km: PositiveFloat
    local_retention: float = Field(default=0.35, ge=0.05, le=0.90)
    weibull_shape_beta: PositiveFloat
    weibull_scale_lambda_days: PositiveFloat
    hazard_align_multiplier: PositiveFloat
    seizure_half_life_days: dict[Level, PositiveFloat]
    seizure_residual_floor: dict[Level, Unit]


class MediaCoverageParams(Contract):
    reference_score: PositiveFloat = 1.0
    same_media_followup_weight: float = Field(default=0.25, ge=0.0, le=1.0)
    sustained_day_bonus: float = Field(default=0.15, ge=0.0, le=1.0)
    prior_elasticity: float = Field(default=0.22, ge=0.0, le=1.0)
    min_log_ratio: float = Field(default=-0.5, ge=-2.0, le=0.0)
    max_log_ratio: float = Field(default=3.5, gt=0.0, le=6.0)


class Persistence(Contract):
    severity_share: dict[int, Unit] = {1: 0.0, 2: 0.15, 3: 0.40, 4: 0.75, 5: 0.90}
    level_share: dict[Level, Unit] = {"L1": 0.0, "L2": 0.40, "L3": 1.0, "L4": 1.0}
    half_life_days: PositiveFloat = 45.0
    controlled_share: Unit = 0.60

    @model_validator(mode="after")
    def monotonic(self) -> Self:
        if set(self.severity_share) != set(range(1, 6)) or set(self.level_share) != set(LEVELS):
            raise ValueError("Incomplete persistence table")
        for shares in (
            [self.severity_share[i] for i in range(1, 6)],
            [self.level_share[level] for level in LEVELS],
        ):
            if shares != sorted(shares):
                raise ValueError("persistence must be non-decreasing in severity and level")
        return self


class Parameters(Contract):
    schema_version: Literal["1.0"]
    severity_base: dict[int, Unit]
    supply_levels: dict[Level, Diffusion]
    storages: dict[Storage, StorageParams]
    outbound: dict[Storage, dict[str, Annotated[float, Field(ge=0.5, le=1.6)]]] = {}
    flow_origin_exp: float = Field(default=0.25, ge=0, le=2)
    flow_dest_exp: float = Field(default=0.50, ge=0, le=2)
    hub_capacity_boost: float = Field(default=0.50, ge=0, le=3)
    hub_transshipment: Unit = 0.85
    nonhub_transshipment: Unit = 0.50
    flow_radiation_mix: Unit = 0.0
    flow_distance_power: float = Field(default=0.0, ge=0.0, le=4.0)
    diffusion_exponent: float = Field(default=0.62, gt=0, le=1)
    spill_volume_exp: float = Field(default=0.35, ge=0, le=1)
    seizure_volume_exp: float = Field(default=0.25, ge=0, le=1)
    small_volume_exp: float = Field(default=0.50, gt=0, le=1)
    severity_spill_multiplier: dict[int, PositiveFloat] = Field(
        default_factory=lambda: {1: 0.90, 2: 0.95, 3: 1.00, 4: 1.12, 5: 1.22}
    )
    pre_exposure_gain: float = Field(default=0.45, ge=0, le=2.0)
    pre_exposure_volume_exp: float = Field(default=0.30, ge=0, le=1.0)
    secondary_redistribution: bool = True
    media_coverage: MediaCoverageParams = Field(default_factory=MediaCoverageParams)
    export_return_share: Unit = 0.70
    foreign_notice_share: Unit = 0.25
    shipment_payload_kg: PositiveFloat = 10_000.0
    shipment_clustering: PositiveFloat = 1.0
    persistence: Persistence = Field(default_factory=Persistence)

    @model_validator(mode="after")
    def complete(self) -> Self:
        if set(self.severity_base) != set(range(1, 6)) or set(self.storages) != set(STORAGES):
            raise ValueError("Incomplete storage/severity table")
        if set(self.severity_spill_multiplier) != set(range(1, 6)):
            raise ValueError("Incomplete severity_spill_multiplier table")
        if set(self.supply_levels) != set(LEVELS):
            raise ValueError("Missing supply level")
        sev = [self.severity_base[i] for i in range(1, 6)]
        if not all(a < b for a, b in zip(sev, sev[1:], strict=False)):
            raise ValueError("severity_base must be strictly increasing from 1 to 5")
        spill = [self.severity_spill_multiplier[i] for i in range(1, 6)]
        if not all(a <= b for a, b in zip(spill, spill[1:], strict=False)):
            raise ValueError("severity_spill_multiplier must be non-decreasing from 1 to 5")
        if self.foreign_notice_share > self.export_return_share:
            raise ValueError("foreign_notice_share must not exceed export_return_share")
        gains = [self.supply_levels[level].diffusion_gain for level in LEVELS]
        lags = [self.supply_levels[level].dist_lag_days for level in LEVELS]
        if not all(a <= b for a, b in zip(gains, gains[1:], strict=False)):
            raise ValueError("diffusion_gain must be non-decreasing across supply levels")
        if not all(a <= b for a, b in zip(lags, lags[1:], strict=False)):
            raise ValueError("dist_lag_days must be non-decreasing across supply levels")
        pre_days = [self.supply_levels[level].pre_exposure_days for level in LEVELS]
        if not all(a <= b for a, b in zip(pre_days, pre_days[1:], strict=False)):
            raise ValueError("pre_exposure_days must be non-decreasing across supply levels")
        for cfg in self.storages.values():
            if set(cfg.seizure_half_life_days) != set(LEVELS) or set(
                cfg.seizure_residual_floor
            ) != set(LEVELS):
                raise ValueError("Missing seizure parameters")
            half_lives = [cfg.seizure_half_life_days[level] for level in LEVELS]
            floors = [cfg.seizure_residual_floor[level] for level in LEVELS]
            if not all(a <= b for a, b in zip(half_lives, half_lives[1:], strict=False)):
                raise ValueError("seizure_half_life_days must be non-decreasing across levels")
            if not all(a <= b for a, b in zip(floors, floors[1:], strict=False)):
                raise ValueError("seizure_residual_floor must be non-decreasing across levels")
        return self
