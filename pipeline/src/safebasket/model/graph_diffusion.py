from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from safebasket.contracts.event import ActiveEvent, volume_scale
from safebasket.contracts.freight import FlowKernels, Freight
from safebasket.contracts.output import Propagation
from safebasket.contracts.reference import NATION, City, Level, Parameters, Storage

from .flow_kernel import source_shares
from .freight import FreightCosts, Matrix

HUB_RETENTION = 0.85
MAX_WAYPOINTS = 2


@dataclass(frozen=True)
class SpreadPath:
    propagation: Propagation
    transit_variance: float


@dataclass(frozen=True)
class Reach:
    import_share: float
    export_share: float
    days: float


@dataclass(frozen=True)
class _StorageFlow:
    import_share: Matrix
    tonnage: Matrix
    local_tonnage: Matrix
    days: Matrix


def event_spill_scale(event: ActiveEvent, params: Parameters) -> float:
    vs = volume_scale(event.involved_volume_kg, event.volume_tier, event.supply_chain_level)
    vol_factor = (vs / 0.55) ** params.spill_volume_exp
    sev_factor = params.severity_spill_multiplier[event.hazard_severity]
    return float(min(1.45, max(0.75, vol_factor * sev_factor)))


def arrival_probability(expected_shipments: float, clustering: float) -> float:
    return float(-math.expm1(-clustering * math.log1p(expected_shipments / clustering)))


def merge_arrivals(first: SpreadPath, second: SpreadPath) -> SpreadPath:
    a, b = first.propagation, second.propagation
    lead = a if a.transfer_weight >= b.transfer_weight else b
    share = a.transfer_weight / (a.transfer_weight + b.transfer_weight)
    gap = a.estimated_transit_days - b.estimated_transit_days
    return SpreadPath(
        lead.model_copy(
            update={
                "transfer_weight": min(
                    0.95, 1.0 - (1.0 - a.transfer_weight) * (1.0 - b.transfer_weight)
                ),
                "estimated_transit_days": b.estimated_transit_days + share * gap,
            }
        ),
        share * first.transit_variance
        + (1.0 - share) * second.transit_variance
        + share * (1.0 - share) * gap**2,
    )


class Network:
    def __init__(
        self,
        cities: dict[str, City],
        freight: Freight,
        params: Parameters,
        kernels: FlowKernels | None = None,
    ):
        self.cities = cities
        self.params = params
        self.kernels = kernels or freight.kernels
        self.costs = FreightCosts(freight.matrix, params)
        self.codes = freight.matrix.codes
        self.index = {code: i for i, code in enumerate(self.codes)}
        self.pops = np.array(
            [float(cities[c].population or 5_000_000) for c in self.codes], dtype=np.float64
        )
        self.is_hub = np.array([cities[c].hub for c in self.codes], dtype=bool)
        self._flows: dict[Storage, _StorageFlow] = {}
        self._reach: dict[tuple[str, Storage, Level], dict[str, Reach]] = {}

    def _flow(self, storage: Storage) -> _StorageFlow:
        if storage not in self._flows:
            kernel, haul = self.kernels[storage], self.costs.haul(storage)
            retained = np.clip(
                self.params.storages[storage].local_retention
                * np.where(self.is_hub, HUB_RETENTION, 1.0),
                0.08,
                0.85,
            )
            share = source_shares(kernel, haul.cost, self.codes) * (1.0 - retained)
            self._flows[storage] = _StorageFlow(
                import_share=share,
                tonnage=share * self.pops,
                local_tonnage=retained * self.pops,
                days=haul.days * kernel.transit_scale,
            )
        return self._flows[storage]

    def reach(self, origin: str, storage: Storage, level: Level) -> dict[str, Reach]:
        key = origin, storage, level
        if key not in self._reach:
            flow, u = self._flow(storage), self.index[origin]
            max_km = self.params.supply_levels[level].max_km
            within = np.arange(len(self.codes)) != u
            if max_km is not None:
                within &= self.costs.km[u] <= max_km
            shipped = np.where(within, flow.tonnage[u], 0.0)
            exported = shipped / (flow.local_tonnage[u] + shipped.sum())
            self._reach[key] = {
                self.codes[j]: Reach(
                    float(flow.import_share[u, j]), float(exported[j]), float(flow.days[u, j])
                )
                for j in np.flatnonzero(within)
            }
        return self._reach[key]

    def route(self, origin: str, target: str) -> tuple[str, ...]:
        i, j = self.index[origin], self.index[target]
        stops = self.costs.waypoints(i, j, self.is_hub, MAX_WAYPOINTS)
        return origin, *(self.codes[k] for k in stops), target

    def spread_with_variance(self, event: ActiveEvent, storage: Storage) -> dict[str, SpreadPath]:
        origin = event.origin_location.adcode
        level = event.supply_chain_level
        rule = self.params.supply_levels[level]
        if origin == NATION.adcode:
            explicit = {d.adcode for d in event.explicit_destinations} & self.cities.keys()
            spill = event_spill_scale(event, self.params)
            share = (
                self.params.export_return_share
                if event.goods_returned
                else self.params.foreign_notice_share
            )
            inferred_weight = min(0.85, max(rule.cutoff, rule.diffusion_gain * share * spill))
            explicit_weight = max(rule.explicit_floor, min(0.95, rule.explicit_gain * spill))
            return {
                code: SpreadPath(
                    propagation=Propagation(
                        target_adcode=code,
                        relation="explicit_destination" if code in explicit else "inferred",
                        path_cities=[NATION.city, self.cities[code].short],
                        estimated_transit_days=rule.dist_lag_days,
                        transfer_weight=explicit_weight if code in explicit else inferred_weight,
                    ),
                    transit_variance=0.0,
                )
                for code in self.codes
            }
        result = {
            origin: SpreadPath(
                propagation=Propagation(
                    relation="local",
                    path_cities=[self.cities[origin].short],
                    estimated_transit_days=0,
                    transfer_weight=1,
                ),
                transit_variance=0.0,
            )
        }
        if level == "L1":
            return result
        explicit = {d.adcode for d in event.explicit_destinations} - {origin}
        gamma = self.params.diffusion_exponent
        spill = event_spill_scale(event, self.params)
        shipments = (event.involved_volume_kg or 0.0) / self.params.shipment_payload_kg
        anywhere = self.reach(origin, storage, "L4")
        within = self.reach(origin, storage, level)
        for target in sorted(within.keys() | explicit):
            hit = within.get(target) or anywhere[target]
            intensity = spill * hit.import_share**gamma
            if target in explicit:
                weight = max(rule.explicit_floor, min(0.95, rule.explicit_gain * intensity))
            else:
                arrival = arrival_probability(
                    shipments * hit.export_share, self.params.shipment_clustering
                )
                weight = max(
                    min(0.95, rule.diffusion_gain * intensity), rule.explicit_floor * arrival
                )
                if weight < rule.cutoff:
                    continue
            nodes = self.route(origin, target)
            result[target] = SpreadPath(
                propagation=Propagation(
                    target_adcode=target,
                    relation="explicit_destination" if target in explicit else "inferred",
                    path_cities=[self.cities[n].short for n in nodes],
                    estimated_transit_days=hit.days,
                    transfer_weight=weight,
                ),
                transit_variance=0.0,
            )
        if self.params.secondary_redistribution and level in ("L3", "L4"):
            for dest in sorted(explicit):
                self._redistribute(result, dest, explicit | {origin}, storage, spill)
        return result

    def _redistribute(
        self,
        result: dict[str, SpreadPath],
        dest: str,
        settled: set[str],
        storage: Storage,
        spill: float,
    ) -> None:
        rule = self.params.supply_levels["L2"]
        parent = result[dest].propagation
        for code, hit in self.reach(dest, storage, "L2").items():
            stop = self.cities[code].short
            if code in settled or stop in parent.path_cities:
                continue
            weight = min(
                0.95,
                parent.transfer_weight
                * rule.diffusion_gain
                * spill
                * hit.import_share**self.params.diffusion_exponent,
            )
            if weight < rule.cutoff:
                continue
            onward = SpreadPath(
                Propagation(
                    target_adcode=code,
                    relation="inferred",
                    path_cities=[*parent.path_cities, stop],
                    estimated_transit_days=parent.estimated_transit_days + hit.days,
                    transfer_weight=weight,
                ),
                0.0,
            )
            known = result.get(code)
            result[code] = merge_arrivals(known, onward) if known else onward

    def spread(self, event: ActiveEvent, storage: Storage) -> dict[str, Propagation]:
        return {
            code: item.propagation
            for code, item in self.spread_with_variance(event, storage).items()
        }
