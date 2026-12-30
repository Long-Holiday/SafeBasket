import csv
import json
from pathlib import Path

import numpy as np
import yaml
from pydantic import TypeAdapter

from safebasket.contracts.calibration import LogisticsFlowRecord
from safebasket.contracts.freight import FreightMatrix
from safebasket.contracts.reference import City, Parameters, Storage
from safebasket.model.flow_kernel import fit_kernels
from safebasket.model.freight import FreightCosts

REF = Path(__file__).resolve().parents[2] / "data_ref"
REPORTED: tuple[Storage, ...] = ("ambient", "chilled")


def main() -> None:
    rows = TypeAdapter(list[City]).validate_json((REF / "cities_340.json").read_bytes())
    cities = {c.adcode: c for c in rows}
    params = Parameters.model_validate(yaml.safe_load((REF / "food_params.yaml").read_bytes()))
    matrix = FreightMatrix.model_validate_json((REF / "freight_matrix.json").read_bytes())
    lines = (REF / "real_inspections/logistics.jsonl").read_text(encoding="utf-8").splitlines()
    records = [LogisticsFlowRecord.model_validate_json(line) for line in lines]
    costs = FreightCosts(matrix, params)
    kernels = fit_kernels(records, cities, costs)
    (REF / "flow_kernels.json").write_text(
        "{\n"
        + ",\n".join(f'"{s}":{json.dumps(k.model_dump())}' for s, k in kernels.items())
        + "\n}\n",
        encoding="utf-8",
    )
    population = np.array([float(cities[code].population or 0) for code in matrix.codes])
    reports = {s: costs.accessibility(s, population, kernels[s].cost_elasticity) for s in REPORTED}
    with (REF / "city_accessibility.csv").open("w", encoding="utf-8", newline="") as file:
        out = csv.writer(file, lineterminator="\n")
        fields = (
            "mean_hours",
            "mean_generalized_cost",
            "potential",
            "reach_12h",
            "reach_24h",
            "reach_48h",
        )
        out.writerow(["adcode", "city", *(f"{s}_{field}" for s in REPORTED for field in fields)])
        for i, code in enumerate(matrix.codes):
            values: list[float] = []
            for report in reports.values():
                averages = (report.mean_hours, report.mean_cost, report.potential)
                values += [round(float(x[i]), 2) for x in averages]
                values += [int(x[i]) for x in report.reachable.values()]
            out.writerow([code, cities[code].city, *values])


if __name__ == "__main__":
    main()
