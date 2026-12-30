from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from safebasket.contracts.freight import FreightMatrix, LowerTriangle
from safebasket.contracts.reference import Parameters, Storage

type Matrix = NDArray[np.float64]


@dataclass(frozen=True)
class Haul:
    cost: Matrix
    days: Matrix


@dataclass(frozen=True)
class Accessibility:
    mean_hours: Matrix
    mean_cost: Matrix
    potential: Matrix
    reachable: dict[int, NDArray[np.int64]]


def _symmetric(rows: LowerTriangle[float | None] | LowerTriangle[float]) -> Matrix:
    n = len(rows)
    out = np.zeros((n, n), dtype=np.float64)
    out[np.tril_indices(n, -1)] = [np.inf if x is None else x for row in rows for x in row]
    return out + out.T


class FreightCosts:
    def __init__(self, matrix: FreightMatrix, params: Parameters):
        self.codes = matrix.codes
        self.params = params
        self.km = _symmetric(matrix.road_km)
        self.road_hours = _symmetric(matrix.road_hours)
        self.rail_hours = _symmetric(matrix.rail_hours)
        self.rail_cost = _symmetric(matrix.rail_cost)

    def haul(self, storage: Storage) -> Haul:
        cfg, tariff = self.params.storages[storage], self.params.road_tariff
        money = cfg.road_tariff_multiplier * (tariff.fixed + tariff.per_km * self.km)
        road = money + cfg.value_of_time * self.road_hours
        rail = (
            self.rail_cost + cfg.value_of_time * self.rail_hours
            if cfg.rail
            else np.full_like(road, np.inf)
        )
        cost = np.minimum(road, rail)
        hours = np.where(rail < road, self.rail_hours, self.road_hours)
        np.fill_diagonal(cost, 0.0)
        np.fill_diagonal(hours, 0.0)
        return Haul(cost, hours / 24.0)

    def accessibility(
        self, storage: Storage, population: Matrix, elasticity: float
    ) -> Accessibility:
        haul = self.haul(storage)
        others = np.where(np.eye(len(self.codes), dtype=bool), 0.0, population[None, :])
        share = others / others.sum(axis=1, keepdims=True)
        safe = np.where(others > 0, haul.cost, 1.0)
        potential = (others * safe**-elasticity).sum(axis=1)
        return Accessibility(
            mean_hours=24.0 * (share * haul.days).sum(axis=1),
            mean_cost=(share * haul.cost).sum(axis=1),
            potential=100.0 * potential / potential.max(),
            reachable={
                hours: np.count_nonzero((haul.days * 24.0 <= hours) & (others > 0), axis=1)
                for hours in (12, 24, 48)
            },
        )

    def waypoints(self, origin: int, target: int, hubs: NDArray[np.bool_], limit: int) -> list[int]:
        direct = self.km[origin, target]
        detour = self.km[origin] + self.km[:, target] - direct
        inner = np.minimum(self.km[origin], self.km[:, target])
        on_route = hubs & (detour <= 0.05 * direct) & (inner >= 0.15 * direct)
        chosen = sorted(np.flatnonzero(on_route), key=lambda k: detour[k])[:limit]
        return sorted((int(k) for k in chosen), key=lambda k: self.km[origin, k])
