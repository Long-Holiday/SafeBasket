import csv
import json
import math
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from pydantic import TypeAdapter

from safebasket.contracts.freight import FreightMatrix
from safebasket.contracts.reference import City

REF = Path(__file__).resolve().parents[2] / "data_ref"
BUNDLE = REF / "china_freight_od_bundle"

MATCH_RADIUS_KM = 10.0
SEATS_AWAY_FROM_REFERENCE_POINT = {"加格达奇区": "232700"}
PROXY_NEIGHBORS = 4
PROXY_DETOUR = 1.35
MAX_DETOUR = 2.5
ROAD_KMH = 72.0
HANDLING_HOURS = 4.0
REST_EVERY_KM = 500.0
REST_HOURS = 4.0
TRUCK_COST_PER_KM = 0.35
FERRY_KMH = 18.0
FERRY_WAIT_HOURS = 2.5
BOHAI_FERRY = ("210200", "370600", 165.0)
QIONGZHOU_FERRY_KM = 30.0
HAINAN = "46"

type Matrix = NDArray[np.float64]


def great_circle(lats: Matrix, lons: Matrix, lat: float, lon: float) -> Matrix:
    a, b = np.radians(lats), math.radians(lat)
    h = np.sin((a - b) / 2) ** 2 + np.cos(a) * math.cos(b) * np.sin(np.radians(lons - lon) / 2) ** 2
    return np.asarray(12742.0 * np.arcsin(np.sqrt(h)), dtype=np.float64)


def rows(name: str) -> list[dict[str, str]]:
    with (BUNDLE / name).open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def match_cities(cities: list[City], lats: Matrix, lons: Matrix) -> dict[str, int]:
    names = {city.city: i for i, city in enumerate(cities)}
    codes = {city.adcode: i for i, city in enumerate(cities)}
    matched: dict[str, int] = {}
    for row in rows("china_cities_accessibility.csv"):
        name = row["name_zh"]
        if row["admin_tier"] == "sar":
            continue
        if name in names:
            matched[row["city_id"]] = names[name]
        elif name in SEATS_AWAY_FROM_REFERENCE_POINT:
            matched[row["city_id"]] = codes[SEATS_AWAY_FROM_REFERENCE_POINT[name]]
        else:
            km = great_circle(lats, lons, float(row["lat"]), float(row["lon"]))
            if km.min() <= MATCH_RADIUS_KM:
                matched[row["city_id"]] = int(km.argmin())
    if len(set(matched.values())) != len(matched):
        raise ValueError("Two freight nodes map to one city")
    return matched


def close_paths(km: Matrix) -> Matrix:
    for k in range(len(km)):
        km = np.minimum(km, km[:, [k]] + km[[k], :])
    return km


def road_hours(km: Matrix) -> Matrix:
    return HANDLING_HOURS + km / ROAD_KMH + REST_HOURS * np.floor(km / REST_EVERY_KM)


def ferry_delay(km: float) -> float:
    return FERRY_WAIT_HOURS + km / FERRY_KMH - km / ROAD_KMH


def build(cities: list[City]) -> FreightMatrix:
    n = len(cities)
    lats = np.array([c.lat for c in cities])
    lons = np.array([c.lon for c in cities])
    straight = np.stack([great_circle(lats, lons, c.lat, c.lon) for c in cities])
    matched = match_cities(cities, lats, lons)
    covered = np.zeros(n, dtype=bool)
    covered[list(matched.values())] = True
    tables = {
        field: np.full((n, n), np.inf)
        for field in ("road_dist_km", "road_time_h", "rail_time_h", "rail_cost_cny_t")
    }
    for row in rows("china_city_od_freight.csv"):
        pair = matched.get(row["origin_id"]), matched.get(row["dest_id"])
        if pair[0] is not None and pair[1] is not None:
            for field, table in tables.items():
                table[pair] = float(row[field] or math.inf)
    source_km, source_hours, rail_hours, rail_cost = tables.values()

    km = np.minimum(source_km, MAX_DETOUR * straight)
    km[~covered] = km[:, ~covered] = np.inf
    for i in np.flatnonzero(~covered):
        near = np.argsort(np.where(covered, straight[i], np.inf), kind="stable")[:PROXY_NEIGHBORS]
        km[i, near] = km[near, i] = PROXY_DETOUR * straight[i, near]
        rail_hours[i] = rail_hours[near[0]] + km[i, near[0]] / ROAD_KMH
        rail_cost[i] = rail_cost[near[0]] + km[i, near[0]] * TRUCK_COST_PER_KM
        rail_hours[:, i], rail_cost[:, i] = rail_hours[i], rail_cost[i]
    np.fill_diagonal(km, 0.0)
    codes = [c.adcode for c in cities]
    dalian, yantai = codes.index(BOHAI_FERRY[0]), codes.index(BOHAI_FERRY[1])
    km[dalian, yantai] = km[yantai, dalian] = BOHAI_FERRY[2]
    km = close_paths(km)

    hours = np.where(np.isclose(km, source_km), source_hours, road_hours(km))
    crossing = km[:, [dalian]] + BOHAI_FERRY[2] + km[[yantai], :]
    hours += ferry_delay(BOHAI_FERRY[2]) * np.isclose(km, np.minimum(crossing, crossing.T))
    island = np.array([code.startswith(HAINAN) for code in codes])
    hours += ferry_delay(QIONGZHOU_FERRY_KM) * (island[:, None] ^ island[None, :])

    def triangle(table: Matrix, digits: int) -> tuple[tuple[float, ...], ...]:
        return tuple(tuple(round(float(x), digits) for x in table[i, :i]) for i in range(n))

    def optional(table: Matrix, digits: int) -> tuple[tuple[float | None, ...], ...]:
        return tuple(
            tuple(x if math.isfinite(x) else None for x in row) for row in triangle(table, digits)
        )

    return FreightMatrix(
        codes=tuple(codes),
        road_km=triangle(km, 1),
        road_hours=triangle(hours, 1),
        rail_hours=optional(rail_hours, 1),
        rail_cost=optional(rail_cost, 1),
    )


if __name__ == "__main__":
    loaded = TypeAdapter(list[City]).validate_json((REF / "cities_340.json").read_bytes())
    matrix = build(sorted(loaded, key=lambda c: c.adcode)).model_dump()
    lines = [f'"codes":{json.dumps(matrix.pop("codes"))}'] + [
        f'"{field}":[\n' + ",\n".join(json.dumps(r, separators=(",", ":")) for r in table) + "\n]"
        for field, table in matrix.items()
    ]
    (REF / "freight_matrix.json").write_text("{" + ",\n".join(lines) + "}\n", encoding="utf-8")
