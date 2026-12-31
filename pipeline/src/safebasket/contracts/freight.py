from datetime import date
from typing import Annotated, Self

from pydantic import Field, NonNegativeFloat, PositiveFloat, model_validator

from .reference import STORAGES, Adcode, Contract, Storage

type LowerTriangle[T] = tuple[tuple[T, ...], ...]


class FreightMatrix(Contract):
    codes: tuple[Adcode, ...]
    road_km: LowerTriangle[PositiveFloat]
    road_hours: LowerTriangle[PositiveFloat]
    rail_hours: LowerTriangle[PositiveFloat | None]
    rail_cost: LowerTriangle[PositiveFloat | None]

    @model_validator(mode="after")
    def triangular(self) -> Self:
        if list(self.codes) != sorted(set(self.codes)):
            raise ValueError("Freight cities must be sorted and distinct")
        shape = list(range(len(self.codes)))
        tables: tuple[LowerTriangle[float | None], ...] = (
            self.road_km,
            self.road_hours,
            self.rail_hours,
            self.rail_cost,
        )
        if any([len(row) for row in table] != shape for table in tables):
            raise ValueError("Freight tables must be complete lower triangles")
        return self


class LogisticsFlowRecord(Contract):
    origin_adcode: Adcode
    target_adcode: Adcode
    storage: Storage
    volume_tons: PositiveFloat
    mean_transit_days: PositiveFloat | None = None
    observed_date: date | None = None

    @model_validator(mode="after")
    def distinct_endpoints(self) -> Self:
        if self.origin_adcode == self.target_adcode:
            raise ValueError("origin_adcode and target_adcode must differ")
        return self


class FlowKernel(Contract):
    cost_elasticity: Annotated[float, Field(gt=0, le=6)]
    home_bias: NonNegativeFloat
    cross_province_elasticity: float = Field(default=0.0, ge=0, le=6)
    transit_scale: Annotated[float, Field(ge=0.25, le=4)] = 1.0
    log_supply: dict[Adcode, float]


type FlowKernels = dict[Storage, FlowKernel]


class Freight(Contract):
    matrix: FreightMatrix
    kernels: FlowKernels

    @model_validator(mode="after")
    def complete(self) -> Self:
        if set(self.kernels) != set(STORAGES):
            raise ValueError("Incomplete flow kernels")
        if any(set(k.log_supply) != set(self.matrix.codes) for k in self.kernels.values()):
            raise ValueError("Flow kernels and freight matrix cover different cities")
        return self
