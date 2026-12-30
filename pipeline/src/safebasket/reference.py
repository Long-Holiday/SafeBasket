from pathlib import Path

import yaml
from pydantic import TypeAdapter

from .contracts.freight import FlowKernel, Freight, FreightMatrix
from .contracts.reference import Adcode, City, Parameters, Storage, Text

ROOT = Path(__file__).resolve().parents[3]


def reference(path: Path) -> tuple[dict[str, City], Freight, Parameters]:
    rows = TypeAdapter(list[City]).validate_json((path / "cities_340.json").read_bytes())
    cities = {c.adcode: c for c in rows}
    if len(cities) != 340 or len(rows) != 340:
        raise ValueError("Expected 340 distinct cities")
    counties = path / "county_names.json"
    if counties.exists():
        names = TypeAdapter(dict[Adcode, tuple[Text, ...]]).validate_json(counties.read_bytes())
        unique = {name for group in names.values() for name in group}
        if names.keys() - cities.keys() or len(unique) != sum(map(len, names.values())):
            raise ValueError("Unknown city or ambiguous county name")
        for code, group in names.items():
            cities[code].counties = group
    freight = Freight(
        matrix=FreightMatrix.model_validate_json((path / "freight_matrix.json").read_bytes()),
        kernels=TypeAdapter(dict[Storage, FlowKernel]).validate_json(
            (path / "flow_kernels.json").read_bytes()
        ),
    )
    if set(freight.matrix.codes) != set(cities):
        raise ValueError("Freight matrix and city table differ")
    params = Parameters.model_validate(yaml.safe_load((path / "food_params.yaml").read_bytes()))
    return cities, freight, params
