from __future__ import annotations

import math
from dataclasses import dataclass

import networkx as nx
import numpy as np
from numpy.typing import NDArray

from safebasket.contracts.calibration import CalibrationArtifact
from safebasket.contracts.event import ActiveEvent, volume_scale
from safebasket.contracts.output import Propagation
from safebasket.contracts.reference import NATION, City, Diffusion, Edge, Level, Parameters, Storage

type Matrix = NDArray[np.float64]


@dataclass(frozen=True, order=True)
class Route:
    cost: float
    days: float
    nodes: tuple[str, ...]


@dataclass(frozen=True)
class SpreadPath:
    propagation: Propagation
    transit_variance: float


def event_spill_scale(event: ActiveEvent, params: Parameters) -> float:
    vs = volume_scale(event.involved_volume_kg, event.volume_tier, event.supply_chain_level)
    vol_factor = (vs / 0.55) ** params.spill_volume_exp
    sev_factor = params.severity_spill_multiplier[event.hazard_severity]
    return float(min(1.45, max(0.75, vol_factor * sev_factor)))


def arrival_probability(expected_shipments: float, clustering: float) -> float:
    return float(-math.expm1(-clustering * math.log1p(expected_shipments / clustering)))


def distance_decay(km: float, radius: float, power: float) -> float:
    if power <= 0.0:
        return math.exp(-km / radius)
    return float((1.0 + km / radius) ** (-power))


def _haversine_km(a: City, b: City) -> float:
    x, y = math.radians(a.lat), math.radians(b.lat)
    h = (
        math.sin((x - y) / 2) ** 2
        + math.cos(x) * math.cos(y) * math.sin(math.radians(a.lon - b.lon) / 2) ** 2
    )
    return 12742.0 * math.asin(math.sqrt(min(1.0, h)))


def bounded_routes(graph: nx.DiGraph[str], origin: str, rule: Diffusion) -> dict[str, Route]:
    best = {origin: Route(0, 0, (origin,))}
    frontier = best.copy()
    for _ in range(rule.max_hops or 0):
        following: dict[str, Route] = {}
        for u, previous in frontier.items():
            for v, edge in graph[u].items():
                if rule.max_km is not None and edge["km"] > rule.max_km:
                    continue
                route = Route(
                    previous.cost + edge["cost"], previous.days + edge["days"], (*previous.nodes, v)
                )
                if v not in best or route < best[v]:
                    best[v] = following[v] = route
        frontier = following
    return best


@dataclass
class _StorageFlow:
    graph: nx.DiGraph[str]
    q: Matrix
    d: Matrix
    km: Matrix
    qd: Matrix
    qd2: Matrix
    local_retention: NDArray[np.float64]


class Network:
    def __init__(
        self,
        cities: dict[str, City],
        edges: list[Edge],
        params: Parameters,
        calibration: CalibrationArtifact | None = None,
    ):
        self.cities = cities
        self.params = params
        self.edges = edges
        self.calibration = calibration
        self.codes = tuple(sorted(cities))
        self.index = {code: i for i, code in enumerate(self.codes)}
        self.pops = np.array(
            [float(cities[c].population or 5_000_000) for c in self.codes], dtype=np.float64
        )
        self.is_hub = np.array([cities[c].hub for c in self.codes], dtype=bool)
        self.eta = np.where(
            self.is_hub, params.hub_transshipment, params.nonhub_transshipment
        ).astype(np.float64)
        self._dist_matrix: Matrix | None = None
        self._intervening: Matrix | None = None
        self._flows: dict[Storage, _StorageFlow] = {}
        self.graphs: dict[Storage, nx.DiGraph[str]] = {}
        self.routes: dict[tuple[str, Storage, Level], dict[str, Route]] = {}
        self._multi: dict[tuple[str, Storage, Level], dict[str, tuple[float, float, float]]] = {}

    def _pair_distances(self) -> tuple[Matrix, Matrix]:
        if self._dist_matrix is None or self._intervening is None:
            lats = np.radians([self.cities[c].lat for c in self.codes])
            lons = np.radians([self.cities[c].lon for c in self.codes])
            dlat = lats[:, None] - lats[None, :]
            dlon = lons[:, None] - lons[None, :]
            h = (
                np.sin(dlat / 2) ** 2
                + np.cos(lats)[:, None] * np.cos(lats)[None, :] * np.sin(dlon / 2) ** 2
            )
            dist = 12742.0 * np.arcsin(np.sqrt(np.clip(h, 0.0, 1.0)))
            n = len(self.codes)
            intervening = np.zeros((n, n), dtype=np.float64)
            for i in range(n):
                order = np.argsort(dist[i], kind="mergesort")
                cum = np.cumsum(self.pops[order])
                s_vals = np.maximum(0.0, cum - self.pops[order] - self.pops[i])
                intervening[i, order] = s_vals
            self._dist_matrix = dist
            self._intervening = intervening
        return self._dist_matrix, self._intervening

    def _flow(self, storage: Storage) -> _StorageFlow:
        if storage in self._flows:
            return self._flows[storage]
        n = len(self.codes)
        cfg = self.params.storages[storage]
        fitted = self.calibration.storages[storage] if self.calibration else None
        radius = cfg.cold_chain_radius_km * (fitted.radius_scale if fitted else 1.0)
        mix = fitted.flow_radiation_mix if fitted else self.params.flow_radiation_mix
        prior_tons = fitted.logistics_prior_tons if fitted else 500.0
        outbound: dict[str, float] = dict(self.params.outbound.get(storage, {}))
        if self.calibration:
            outbound.update(self.calibration.outbound_overrides.get(storage, {}))

        edge_map: dict[tuple[int, int], tuple[float, float]] = {}
        for e in self.edges:
            edge_map[self.index[e.source], self.index[e.target]] = (e.km, e.days)

        obs_volume: dict[tuple[int, int], float] = {}
        obs_days: dict[tuple[int, int], float] = {}
        if self.calibration:
            for obs in self.calibration.logistics_edges:
                if obs.storage != storage:
                    continue
                pair = (self.index[obs.source], self.index[obs.target])
                obs_volume[pair] = obs_volume.get(pair, 0.0) + obs.observed_tons
                if obs.mean_transit_days is not None:
                    prev_v = obs_volume[pair] - obs.observed_tons
                    prev_d = obs_days.get(pair, obs.mean_transit_days)
                    obs_days[pair] = (
                        prev_d * prev_v + obs.mean_transit_days * obs.observed_tons
                    ) / obs_volume[pair]
                if pair not in edge_map:
                    a, b = self.cities[obs.source], self.cities[obs.target]
                    plateau = {a.adcode[:2], b.adcode[:2]} & {"54", "63"}
                    detour = 1.50 if plateau else 1.35 if a.province != b.province else 1.20
                    km_est = max(1.0, _haversine_km(a, b) * detour)
                    edge_map[pair] = (km_est, (km_est / 65.0 + 4.0) / 24.0)

        f_grav = np.zeros((n, n), dtype=np.float64)
        km_mat = np.zeros((n, n), dtype=np.float64)
        d_mat = np.zeros((n, n), dtype=np.float64)
        tau0 = 50.0
        o_exp = self.params.flow_origin_exp
        d_exp = self.params.flow_dest_exp
        hub_boost = self.params.hub_capacity_boost
        dist_power = self.params.flow_distance_power

        for (i, j), (km, days) in edge_map.items():
            alpha = outbound.get(self.codes[i][:2], 1.0)
            hi = 1.0 + hub_boost if self.is_hub[i] else 1.0
            pi = self.pops[i] / 5_000_000.0
            pj = self.pops[j] / 5_000_000.0
            f_grav[i, j] = (
                alpha * hi * (pi**o_exp) * (pj**d_exp) * distance_decay(km, radius, dist_power)
            )
            km_mat[i, j] = km
            v_obs = obs_volume.get((i, j), 0.0)
            if v_obs > 0 and (i, j) in obs_days:
                d_mat[i, j] = (tau0 * days + v_obs * obs_days[i, j]) / (tau0 + v_obs)
            else:
                d_mat[i, j] = days

        g_sum = float(f_grav.sum())
        f_prior = f_grav / g_sum if g_sum > 0 else f_grav
        if mix > 0:
            _, s_mat = self._pair_distances()
            f_rad = np.zeros((n, n), dtype=np.float64)
            for i, j in edge_map:
                alpha = outbound.get(self.codes[i][:2], 1.0)
                pi, pj, sij = self.pops[i], self.pops[j], s_mat[i, j]
                denom = (pi + sij) * (pi + pj + sij)
                f_rad[i, j] = alpha * (pi * pj) / denom if denom > 0 else 0.0
            r_sum = float(f_rad.sum())
            if r_sum > 0:
                f_prior = (1.0 - mix) * f_prior + mix * (f_rad / r_sum)

        f_fused = prior_tons * f_prior
        for (i, j), v_obs in obs_volume.items():
            f_fused[i, j] += v_obs

        r_local = np.clip(
            cfg.local_retention * np.where(self.is_hub, 0.85, 1.0), 0.08, 0.85
        ).astype(np.float64)
        inflow = f_fused.sum(axis=0)
        q = np.divide(
            f_fused * (1.0 - r_local)[None, :],
            inflow[None, :],
            out=np.zeros_like(f_fused),
            where=inflow[None, :] > 0,
        )

        graph: nx.DiGraph[str] = nx.DiGraph()
        graph.add_nodes_from(self.codes)
        for i, j in edge_map:
            q_ij = float(q[i, j])
            graph.add_edge(
                self.codes[i],
                self.codes[j],
                cost=-math.log(max(1e-6, q_ij)),
                days=float(d_mat[i, j]),
                km=float(km_mat[i, j]),
            )

        qd = q * d_mat
        qd2 = q * (d_mat**2)
        flow = _StorageFlow(
            graph=graph,
            q=q,
            d=d_mat,
            km=km_mat,
            qd=qd,
            qd2=qd2,
            local_retention=r_local,
        )
        self._flows[storage] = flow
        self.graphs[storage] = graph
        return flow

    def graph(self, storage: Storage) -> nx.DiGraph[str]:
        return self._flow(storage).graph

    def paths(self, origin: str, storage: Storage, level: Level) -> dict[str, Route]:
        key = origin, storage, level
        if key not in self.routes:
            graph = self.graph(storage)
            rule = self.params.supply_levels[level]
            if rule.max_hops is not None:
                paths = bounded_routes(graph, origin, rule)
            else:
                costs, nodes = nx.single_source_dijkstra(graph, origin, weight="cost")
                paths = {
                    v: Route(
                        costs[v],
                        sum(graph[x][y]["days"] for x, y in zip(path, path[1:], strict=False)),
                        tuple(path),
                    )
                    for v, path in nodes.items()
                }
            self.routes[key] = paths
        return self.routes[key]

    def multipath(
        self, origin: str, storage: Storage, level: Level
    ) -> dict[str, tuple[float, float, float]]:
        key = origin, storage, level
        if key in self._multi:
            return self._multi[key]
        if level == "L1":
            self._multi[key] = {}
            return {}
        flow = self._flow(storage)
        rule = self.params.supply_levels[level]
        u = self.index[origin]
        max_hops = rule.max_hops if rule.max_hops is not None else 8
        if rule.max_km is not None:
            mask = (flow.km > 0) & (flow.km <= rule.max_km)
            q = np.where(mask, flow.q, 0.0)
            qd = np.where(mask, flow.qd, 0.0)
            qd2 = np.where(mask, flow.qd2, 0.0)
        else:
            q, qd, qd2 = flow.q, flow.qd, flow.qd2

        w = q[u].copy()
        w[u] = 0.0
        t1 = qd[u].copy()
        t1[u] = 0.0
        t2 = qd2[u].copy()
        t2[u] = 0.0

        total_w = w.copy()
        total_t1 = t1.copy()
        total_t2 = t2.copy()
        for _ in range(max_hops - 1):
            if float(w.max()) < 1e-6:
                break
            m = w * self.eta
            tm = t1 * self.eta
            vm = t2 * self.eta
            w_next = m @ q
            t1_next = tm @ q + m @ qd
            t2_next = vm @ q + 2.0 * (tm @ qd) + m @ qd2
            w_next[u] = 0.0
            t1_next[u] = 0.0
            t2_next[u] = 0.0
            total_w += w_next
            total_t1 += t1_next
            total_t2 += t2_next
            w, t1, t2 = w_next, t1_next, t2_next

        result: dict[str, tuple[float, float, float]] = {}
        for j, code in enumerate(self.codes):
            if j == u:
                continue
            hit = float(total_w[j])
            if hit <= 0.0:
                continue
            hit = min(hit, float(1.0 - flow.local_retention[j]))
            mean_d = float(total_t1[j] / total_w[j])
            var_d = max(0.0, float(total_t2[j] / total_w[j]) - mean_d * mean_d)
            result[code] = (hit, mean_d, var_d)
        self._multi[key] = result
        return result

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
        multi = self.multipath(origin, storage, level)
        paths = self.paths(origin, storage, level)
        gamma = self.params.diffusion_exponent
        spill = event_spill_scale(event, self.params)
        shipments = (event.involved_volume_kg or 0.0) / self.params.shipment_payload_kg
        route_nodes: dict[str, tuple[str, ...]] = {origin: (origin,)}
        for target in sorted((multi.keys() | explicit) - {origin}):
            metrics = multi.get(target)
            if metrics is None and target in explicit:
                metrics = self.multipath(origin, storage, "L4").get(target)
            route = paths.get(target)
            if route is None:
                route = self.paths(origin, storage, "L4").get(target)
            if route is None:
                raise ValueError(f"Unreachable named destination: {target}")
            hit_prob = metrics[0] if metrics is not None else math.exp(-route.cost)
            mean_days = metrics[1] if metrics is not None else route.days
            var_days = metrics[2] if metrics is not None else 0.0
            effective_hit = hit_prob**gamma
            if target in explicit:
                weight = max(
                    rule.explicit_floor, min(0.95, rule.explicit_gain * spill * effective_hit)
                )
            else:
                arrival = arrival_probability(shipments * hit_prob, self.params.shipment_clustering)
                weight = max(
                    min(0.95, rule.diffusion_gain * spill * effective_hit),
                    rule.explicit_floor * arrival,
                )
                if weight < rule.cutoff:
                    continue
            route_nodes[target] = route.nodes
            result[target] = SpreadPath(
                propagation=Propagation(
                    target_adcode=target,
                    relation="explicit_destination" if target in explicit else "inferred",
                    path_cities=[self.cities[n].short for n in route.nodes],
                    estimated_transit_days=mean_days,
                    transfer_weight=weight,
                ),
                transit_variance=var_days,
            )
        if self.params.secondary_redistribution and level in ("L3", "L4") and explicit:
            sec_rule = self.params.supply_levels["L2"]
            for dest in sorted(explicit):
                dest_spread = result[dest]
                dest_nodes = route_nodes[dest]
                dest_weight = dest_spread.propagation.transfer_weight
                dest_days = dest_spread.propagation.estimated_transit_days
                dest_var = dest_spread.transit_variance
                sec_multi = self.multipath(dest, storage, "L2")
                sec_paths = self.paths(dest, storage, "L2")
                for nb, (sh, sd, sv) in sorted(sec_multi.items()):
                    if nb == origin or nb in explicit or nb in dest_nodes:
                        continue
                    sec_route = sec_paths.get(nb)
                    if sec_route is None:
                        continue
                    sw = min(0.95, dest_weight * sec_rule.diffusion_gain * spill * (sh**gamma))
                    if sw < sec_rule.cutoff:
                        continue
                    cand_cities = [
                        *dest_spread.propagation.path_cities,
                        *(self.cities[n].short for n in sec_route.nodes[1:]),
                    ]
                    cand_days = dest_days + sd
                    cand_var = dest_var + sv
                    prev = result.get(nb)
                    if prev is None:
                        result[nb] = SpreadPath(
                            propagation=Propagation(
                                relation="inferred",
                                path_cities=cand_cities,
                                estimated_transit_days=cand_days,
                                transfer_weight=sw,
                            ),
                            transit_variance=cand_var,
                        )
                    else:
                        prev_w = prev.propagation.transfer_weight
                        combined_w = min(0.95, 1.0 - (1.0 - prev_w) * (1.0 - sw))
                        if sw > prev_w:
                            result[nb] = SpreadPath(
                                propagation=Propagation(
                                    relation="inferred",
                                    path_cities=cand_cities,
                                    estimated_transit_days=cand_days,
                                    transfer_weight=combined_w,
                                ),
                                transit_variance=cand_var,
                            )
                        else:
                            result[nb] = SpreadPath(
                                propagation=prev.propagation.model_copy(
                                    update={"transfer_weight": combined_w}
                                ),
                                transit_variance=prev.transit_variance,
                            )
        return result

    def spread(self, event: ActiveEvent, storage: Storage) -> dict[str, Propagation]:
        return {
            code: item.propagation
            for code, item in self.spread_with_variance(event, storage).items()
        }
