from __future__ import annotations

import math
from dataclasses import dataclass

import networkx as nx

from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.output import Propagation
from safebasket.contracts.reference import City, Diffusion, Edge, Food, Level, Parameters


@dataclass(frozen=True, order=True)
class Route:
    cost: float
    days: float
    nodes: tuple[str, ...]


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


class Network:
    def __init__(self, cities: dict[str, City], edges: list[Edge], params: Parameters):
        self.cities = cities
        self.params = params
        self.edges = edges
        self.graphs: dict[Food, nx.DiGraph[str]] = {}
        self.routes: dict[tuple[str, Food, Level], dict[str, Route]] = {}

    def graph(self, food: Food) -> nx.DiGraph[str]:
        if food not in self.graphs:
            graph: nx.DiGraph[str] = nx.DiGraph()
            graph.add_nodes_from(self.cities)
            radius = self.params.categories[food].cold_chain_radius_km
            for e in self.edges:
                pop = self.cities[e.target].population or 5_000_000
                alpha = self.params.outbound.get(food, {}).get(e.source[:2], 1.0)
                affinity = alpha * (pop / 5_000_000) ** 0.25 * math.exp(-e.km / radius)
                graph.add_edge(
                    e.source,
                    e.target,
                    cost=-math.log(min(0.95, max(0.02, affinity))),
                    days=e.days,
                    km=e.km,
                )
            self.graphs[food] = graph
        return self.graphs[food]

    def paths(self, origin: str, food: Food, level: Level) -> dict[str, Route]:
        key = origin, food, level
        if key not in self.routes:
            graph = self.graph(food)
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

    def spread(self, event: ActiveEvent, food: Food) -> dict[str, Propagation]:
        origin = event.origin_location.adcode
        level = event.supply_chain_level
        rule = self.params.supply_levels[level]
        result = {
            origin: Propagation(
                relation="local",
                path_cities=[self.cities[origin].short],
                estimated_transit_days=0,
                transfer_weight=1,
            )
        }
        if level == "L1":
            return result
        explicit = {d.adcode for d in event.explicit_destinations}
        paths = self.paths(origin, food, level)
        for target in sorted((paths.keys() | explicit) - {origin}):
            route = paths.get(target)
            if route is None:
                route = self.paths(origin, food, "L4").get(target)
            if route is None:
                raise ValueError(f"Unreachable named destination: {target}")
            rate = math.exp(-route.cost)
            if target in explicit:
                weight = max(rule.explicit_floor, rule.explicit_gain * rate)
            else:
                weight = rule.diffusion_gain * rate
                if weight < rule.cutoff:
                    continue
            result[target] = Propagation(
                relation="explicit_destination" if target in explicit else "inferred",
                path_cities=[self.cities[n].short for n in route.nodes],
                estimated_transit_days=route.days,
                transfer_weight=weight,
            )
        return result
