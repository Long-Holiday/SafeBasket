from __future__ import annotations

import math
from dataclasses import dataclass, replace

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
class Delivery:
    shipment_share: float
    exposure: float
    days: float
    via: str | None = None


@dataclass(frozen=True)
class Arrival:
    weight: float
    days: float
    variance: float
    via: str | None
    redistribution_share: float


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


def merge_arrivals(
    paths: list[Delivery], shipments: float, clustering: float, explicit_floor: float
) -> Arrival:
    mass = math.fsum(p.shipment_share for p in paths)
    shipment_signal = explicit_floor * arrival_probability(shipments * mass, clustering)
    exposure = math.fsum(p.exposure for p in paths)
    weight = max(min(0.95, exposure), shipment_signal)
    if len(paths) == 1:
        path = paths[0]
        return Arrival(weight, path.days, 0.0, path.via, float(path.via is not None))
    per_share = shipment_signal / mass if mass else 0.0
    pairs = [(p, p.exposure + per_share * p.shipment_share) for p in paths]
    total = math.fsum(w for _, w in pairs)
    if total == 0.0:
        return Arrival(0.0, 0.0, 0.0, None, 0.0)
    lead = min(pairs, key=lambda pair: (-pair[1], pair[0].days, pair[0].via or ""))[0]
    mean = math.fsum(w * p.days for p, w in pairs) / total
    variance = math.fsum(w * (p.days - mean) ** 2 for p, w in pairs) / total
    redistributed = math.fsum(w for p, w in pairs if p.via is not None) / total
    return Arrival(weight, mean, variance, lead.via, redistributed)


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
        shipments = (event.involved_volume_kg or 0.0) / self.params.shipment_payload_kg
        for target, paths in self._deliveries(event, storage, explicit).items():
            arrival = merge_arrivals(
                paths, shipments, self.params.shipment_clustering, rule.explicit_floor
            )
            if target not in explicit and arrival.weight < rule.cutoff:
                continue
            nodes = self.route(origin, arrival.via or target)
            if arrival.via:
                nodes = (*(code for code in nodes if code != target), target)
            result[target] = SpreadPath(
                propagation=Propagation(
                    target_adcode=target,
                    redistribution_share=arrival.redistribution_share,
                    relation="explicit_destination" if target in explicit else "inferred",
                    path_cities=[self.cities[n].short for n in nodes],
                    estimated_transit_days=arrival.days,
                    transfer_weight=paths[0].exposure if target in explicit else arrival.weight,
                ),
                transit_variance=arrival.variance,
            )
        return result

    def _deliveries(
        self, event: ActiveEvent, storage: Storage, explicit: set[str]
    ) -> dict[str, list[Delivery]]:
        origin = event.origin_location.adcode
        level = event.supply_chain_level
        rule = self.params.supply_levels[level]
        spill = event_spill_scale(event, self.params)
        within = self.reach(origin, storage, level)
        paths: dict[str, list[Delivery]] = {}
        for target in sorted(within.keys() | explicit):
            hit = within.get(target) or self.reach(origin, storage, "L4")[target]
            intensity = spill * hit.import_share**self.params.diffusion_exponent
            exposure = rule.diffusion_gain * intensity
            if target in explicit:
                exposure = max(rule.explicit_floor, min(0.95, rule.explicit_gain * intensity))
            mass = hit.export_share if target in within else 0.0
            paths[target] = [Delivery(mass, exposure, hit.days)]
        if not self.params.secondary_redistribution or level not in ("L3", "L4"):
            return paths
        local = self.params.supply_levels["L2"]
        for hub in sorted(explicit):
            parent = paths[hub][0]
            forwarded = 0.0
            for target, hit in self.reach(hub, storage, "L2").items():
                if target in explicit or target not in paths:
                    continue
                transition = local.diffusion_gain * hit.export_share
                forwarded += transition
                paths[target].append(
                    Delivery(
                        parent.shipment_share * transition,
                        parent.exposure * transition,
                        parent.days + local.dist_lag_days + hit.days,
                        hub,
                    )
                )
            paths[hub][0] = replace(
                parent, shipment_share=parent.shipment_share * (1.0 - forwarded)
            )
        return paths

    def spread(self, event: ActiveEvent, storage: Storage) -> dict[str, Propagation]:
        return {
            code: item.propagation
            for code, item in self.spread_with_variance(event, storage).items()
        }
