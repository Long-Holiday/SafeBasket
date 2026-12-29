import json
import math
from pathlib import Path

from pydantic import TypeAdapter

from safebasket.contracts.reference import City, Edge

REF = Path(__file__).resolve().parents[2] / "data_ref"


def distance(a: City, b: City) -> float:
    x, y = math.radians(a.lat), math.radians(b.lat)
    h = (
        math.sin((x - y) / 2) ** 2
        + math.cos(x) * math.cos(y) * math.sin(math.radians(a.lon - b.lon) / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(h))


def build(cities: list[City]) -> list[Edge]:
    edges = []
    for a in cities:
        neighbors = sorted((distance(a, b), b.adcode, b) for b in cities if a != b)
        for i, (d, _, b) in enumerate(neighbors):
            regional = a.province == b.province and (a.hub or b.hub)
            trunk = a.hub and b.hub and d <= 2400
            if not (regional or trunk or (i < 6 and d <= 350)):
                continue
            plateau = {a.adcode[:2], b.adcode[:2]} & {"54", "63"}
            detour = 1.50 if plateau else 1.35 if a.province != b.province else 1.20
            km = round(d * detour, 2)
            edges.append(
                Edge(source=a.adcode, target=b.adcode, km=km, days=round((km / 65 + 4) / 24, 5))
            )
    return sorted(edges, key=lambda edge: (edge.source, edge.target))


if __name__ == "__main__":
    cities = TypeAdapter(list[City]).validate_json((REF / "cities_340.json").read_bytes())
    edges = build(cities)
    (REF / "cold_chain_graph.json").write_text(
        "[\n"
        + ",\n".join(json.dumps(edge.model_dump(), separators=(",", ":")) for edge in edges)
        + "\n]\n",
        encoding="utf-8",
    )
