import math
from collections import defaultdict
from datetime import date, timedelta

import numpy as np

from safebasket.contracts.calibration import LogisticsFlowRecord
from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.freight import Freight
from safebasket.contracts.reference import STORAGES, City, Parameters, Storage

from .flow_kernel import fit_kernels, mean_log_share, observed_batches, source_shares
from .freight import FreightCosts, Matrix
from .graph_diffusion import Network

type Flows = dict[Storage, Matrix]


def _flow_scores(test: Flows, prediction: Flows, full: Flows) -> tuple[float, float, float]:
    log_share = overlap = 0.0
    shifts: list[float] = []
    total = sum(float(batches.sum()) for batches in test.values())
    for storage, seen in test.items():
        shares = prediction[storage]
        shift = 0.5 * np.abs(shares - full[storage]).sum(axis=0)
        shifts.append(float(shift.mean()))
        if seen.any():
            log_share += float(seen.sum()) * mean_log_share(seen, shares)
            overlap += float(np.minimum(seen, shares * seen.sum(axis=0)).sum())
    return log_share / total, overlap / total, float(np.mean(shifts))


def provenance_scores(
    logistics: list[LogisticsFlowRecord],
    cities: dict[str, City],
    costs: FreightCosts,
    full_shares: Flows,
) -> dict[str, dict[str, float]]:
    codes = costs.codes
    provinces = np.array([code[:2] for code in codes])
    observed = observed_batches(logistics, codes)
    reports: dict[str, dict[str, float]] = {}
    for province in sorted({r.target_adcode[:2] for r in logistics}):
        held_out = provinces == province
        test = {s: counts * held_out for s, counts in observed.items()}
        kernels = fit_kernels(
            [r for r in logistics if r.target_adcode[:2] != province], cities, costs
        )
        shares = {s: source_shares(kernels[s], costs.haul(s).cost, codes) for s in STORAGES}
        score, overlap, shift = _flow_scores(test, shares, full_shares)
        reports[province] = {
            "batches": sum(float(counts.sum()) for counts in test.values()),
            "uniform": round(-math.log(len(codes) - 1), 6),
            "kernel": round(score, 6),
            "flow_overlap": round(overlap, 6),
            "mean_source_shift": round(shift, 6),
        }
    return reports


def _percentile(values: Matrix, hit: float) -> float:
    below = float((values < hit).sum() + 0.5 * ((values == hit).sum() - 1))
    return below / (len(values) - 1)


def named_destination_auc(
    events: list[ActiveEvent], network: Network, shares: Flows
) -> dict[str, float]:
    ranks: list[float] = []
    logs: list[float] = []
    for event in events:
        code = event.origin_location.adcode
        if code not in network.index:
            continue
        origin = network.index[code]
        for destination in event.explicit_destinations:
            target = network.index.get(destination.adcode, origin)
            if target == origin:
                continue
            for storage in event.storages:
                column = np.delete(shares[storage][:, target], target)
                hit = shares[storage][origin, target]
                ranks.append(_percentile(column, hit))
                logs.append(math.log(max(hit, 1e-6)))
    if not ranks:
        return {"pairs": 0}
    return {
        "pairs": len(ranks),
        "source_auc": round(float(np.mean(ranks)), 4),
        "mean_log_share": round(float(np.mean(logs)), 4),
    }


def replay_destinations(
    events: list[ActiveEvent],
    logistics: list[LogisticsFlowRecord],
    cities: dict[str, City],
    freight: Freight,
    params: Parameters,
) -> dict[str, float]:
    cases: dict[date, list[tuple[str, Storage, str]]] = defaultdict(list)
    for event in events:
        origin = event.origin_location.adcode
        first = min(source.published_at for source in event.media_sources)
        for destination in event.explicit_destinations:
            target = destination.adcode
            if origin == target or origin not in cities or target not in cities:
                continue
            for storage in sorted(event.storages):
                cases[first].append((origin, storage, target))
    if not cases:
        return {"pairs": 0}

    costs = FreightCosts(freight.matrix, params)
    budget = math.ceil((len(costs.codes) - 1) / 10)
    unseen_pairs = 0
    ranks: dict[str, list[float]] = defaultdict(list)
    covered = dict.fromkeys(("exposure", "shipment", "unseen_exposure", "unseen_shipment"), 0.0)
    for day, pairs in sorted(cases.items()):
        kernels = fit_kernels(logistics, cities, costs, as_of=day - timedelta(days=1))
        destination_provinces = {
            r.target_adcode[:2]
            for r in logistics
            if r.observed_date is None or r.observed_date < day
        }
        network = Network(cities, freight, params, kernels)
        for origin, storage, target in pairs:
            reach = network.reach(origin, storage, "L4")
            actual = reach[target]
            unseen = target[:2] not in destination_provinces
            unseen_pairs += int(unseen)
            for name, values, hit in (
                (
                    "exposure",
                    np.array([r.import_share for r in reach.values()]),
                    actual.import_share,
                ),
                (
                    "shipment",
                    np.array([r.export_share for r in reach.values()]),
                    actual.export_share,
                ),
            ):
                ranks[name].append(_percentile(values, hit))
                remaining = budget - int((values > hit).sum())
                credit = min(1.0, max(0, remaining) / int((values == hit).sum()))
                covered[name] += credit
                if unseen:
                    covered[f"unseen_{name}"] += credit
    return {
        "pairs": len(ranks["exposure"]),
        "publication_dates": len(cases),
        "candidate_budget": budget,
        "unseen_province_pairs": unseen_pairs,
        **{f"{name}_percentile": round(float(np.mean(v)), 4) for name, v in ranks.items()},
        **{f"{name}_covered": round(count, 4) for name, count in covered.items()},
    }
