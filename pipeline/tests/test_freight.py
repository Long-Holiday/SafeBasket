import json
import math
from datetime import timedelta
from itertools import permutations
from pathlib import Path

import numpy as np
import pytest

from safebasket.contracts.event import ActiveEvent, Food
from safebasket.contracts.freight import FlowKernel, FreightMatrix, LogisticsFlowRecord
from safebasket.contracts.reference import STORAGES
from safebasket.model.flow_backtest import replay_destinations
from safebasket.model.flow_kernel import (
    fit_kernels,
    mean_log_share,
    observed_batches,
    source_shares,
)
from safebasket.model.freight import FreightCosts
from safebasket.model.graph_diffusion import (
    Delivery,
    Network,
    arrival_probability,
    merge_arrivals,
)
from safebasket.model.impulse_curve import event_signal
from safebasket.state.deduplicator import activate

REF = Path(__file__).parents[2] / "data_ref"


@pytest.fixture(scope="module")
def batches():
    lines = (REF / "real_inspections/logistics.jsonl").read_text(encoding="utf-8").splitlines()
    return [LogisticsFlowRecord.model_validate_json(line) for line in lines]


def test_every_city_pair_has_a_metric_road_path(refs):
    costs = FreightCosts(refs[1].matrix, refs[2])
    km = costs.km
    assert km.shape == (340, 340) and np.isfinite(km).all()
    for k in range(len(km)):
        assert (km <= km[:, [k]] + km[[k], :] + 0.5).all()
    speed = km / np.maximum(costs.road_hours, 1e-9)
    assert speed[~np.eye(340, dtype=bool)].max() < 80


@pytest.mark.parametrize(
    ("a", "b", "km", "hours"),
    [
        ("210200", "370600", (150, 200), (12, 20)),
        ("370600", "371000", (60, 170), (4, 8)),
        ("460100", "440800", (150, 200), (9, 14)),
        ("429004", "420100", (80, 170), (4, 8)),
    ],
)
def test_known_source_defects_are_repaired(refs, a, b, km, hours):
    costs = FreightCosts(refs[1].matrix, refs[2])
    i, j = costs.codes.index(a), costs.codes.index(b)
    assert km[0] <= costs.km[i, j] <= km[1]
    assert hours[0] <= costs.road_hours[i, j] <= hours[1]


def test_incomplete_freight_table_is_rejected(refs):
    data = refs[1].matrix.model_dump()
    data["rail_cost"] = data["rail_cost"][:-1]
    with pytest.raises(ValueError, match="lower triangles"):
        FreightMatrix.model_validate(data)


def test_short_lived_food_never_waits_for_a_freight_train(refs):
    costs = FreightCosts(refs[1].matrix, refs[2])
    for storage in ("chilled", "perishable", "live"):
        np.testing.assert_allclose(costs.haul(storage).days * 24, costs.road_hours)
    assert (costs.haul("ambient").days * 24 > costs.road_hours).any()


def test_border_cost_penalty_is_monotone_and_legacy_kernels_keep_their_odds():
    codes = ("110000", "120000", "130100", "130200")
    cost = np.array(
        [[0, 200, 100, 100], [200, 0, 200, 200], [100, 200, 0, 100], [100, 200, 100, 0]],
        dtype=float,
    )
    legacy = FlowKernel.model_validate(
        {"cost_elasticity": 1.0, "home_bias": 0.0, "log_supply": dict.fromkeys(codes, 0.0)}
    )
    before = source_shares(legacy, cost, codes)
    np.testing.assert_allclose(before[:, 3], [0.4, 0.2, 0.4, 0.0])
    fitted = legacy.model_copy(update={"cross_province_elasticity": 1.0})
    after = source_shares(fitted, cost, codes)
    np.testing.assert_allclose(after[:, 3] / after[2, 3], [0.5, 1 / 6, 1.0, 0.0])
    np.testing.assert_allclose(after.sum(axis=0), 1.0)
    assert not np.diag(after).any()


def test_shares_and_shipments_are_conserved(refs):
    net = Network(*refs)
    for storage in STORAGES:
        flow = net._flow(storage)
        retained = flow.local_tonnage / net.pops
        np.testing.assert_allclose(flow.import_share.sum(axis=0), 1.0 - retained)
        for level in ("L2", "L3"):
            reach = net.reach("230100", storage, level)
            assert 0.0 < sum(hit.export_share for hit in reach.values()) < 1.0
            assert all(hit.days > 0.0 for hit in reach.values())
    assert (
        max(
            net.costs.km[net.index["230100"], net.index[c]]
            for c in net.reach("230100", "frozen", "L2")
        )
        <= 250
    )
    assert not net.reach("230100", "frozen", "L1")


def test_route_follows_the_road_through_transit_hubs(refs):
    net = Network(*refs)
    route = net.route("230100", "440100")
    legs = [
        net.costs.km[net.index[a], net.index[b]] for a, b in zip(route, route[1:], strict=False)
    ]
    direct = net.costs.km[net.index["230100"], net.index["440100"]]
    assert len(route) > 2 and sum(legs) <= 1.12 * direct


def test_converging_routes_share_one_shipment_budget_and_ignore_merge_order():
    paths = [Delivery(0.1, 0.2, 1), Delivery(0.3, 0.1, 4, "B"), Delivery(0.1, 0.1, 7, "C")]
    merged = merge_arrivals(paths, 6, 1, 0.8)
    for order in permutations(paths):
        assert merge_arrivals(list(order), 6, 1, 0.8) == merged
    assert merged.weight == pytest.approx(0.8 * 3 / 4)
    weights = np.array([0.32, 0.46, 0.22])
    days = np.array([1, 4, 7])
    assert merged.via == "B"
    assert merged.days == pytest.approx(weights @ days)
    assert merged.variance == pytest.approx(weights @ (days - merged.days) ** 2)
    assert merged.redistribution_share == pytest.approx(0.68)
    unknown = merge_arrivals(paths, 0, 1, 0.8)
    assert unknown.weight == pytest.approx(0.4)
    assert unknown.days == pytest.approx(3.25)


def test_real_relay_flows_conserve_shipments_and_charge_handling_once(refs):
    net = Network(*refs)
    local = refs[2].supply_levels["L2"]
    saw_convergence = False
    for line in (REF / "real_inspections/events.jsonl").read_text().splitlines():
        event = ActiveEvent.model_validate_json(line)
        origin = event.origin_location.adcode
        named = {d.adcode for d in event.explicit_destinations} - {origin}
        if not named or origin not in net.index or event.supply_chain_level not in ("L3", "L4"):
            continue
        for storage in event.storages:
            direct = net.reach(origin, storage, event.supply_chain_level)
            deliveries = net._deliveries(event, storage, named)
            saw_convergence |= any(len(paths) > 2 for paths in deliveries.values())
            for hub in named:
                (retained,) = deliveries[hub]
                onward = [
                    (code, p) for code, paths in deliveries.items() for p in paths if p.via == hub
                ]
                assert retained.shipment_share + math.fsum(
                    p.shipment_share for _, p in onward
                ) == pytest.approx(direct[hub].export_share, abs=1e-14)
                for code, path in onward:
                    assert code not in named and code != origin
                    edge = net.reach(hub, storage, "L2")[code]
                    distance = -math.log(direct[hub].export_share) - math.log(
                        local.diffusion_gain * edge.export_share
                    )
                    assert path.shipment_share == pytest.approx(math.exp(-distance))
                    assert path.days == pytest.approx(
                        direct[hub].days + local.dist_lag_days + edge.days
                    )
    assert saw_convergence


def test_display_waypoints_do_not_change_arrival_or_exposure(report, refs, now, monkeypatch):
    event = activate(report)
    net = Network(*refs)
    original = net.spread_with_variance(event, "frozen")
    monkeypatch.setattr(net, "route", lambda origin, target: (origin, target))
    simplified = net.spread_with_variance(event, "frozen")
    assert original.keys() == simplified.keys()
    assert (
        original["140100"].propagation.path_cities != simplified["140100"].propagation.path_cities
    )

    def signals(spread):
        return event_signal(
            event,
            "frozen",
            [p.propagation for p in spread.values()],
            refs[2],
            now.date(),
            [p.transit_variance for p in spread.values()],
        ).values

    np.testing.assert_array_equal(signals(original), signals(simplified))


def test_kernel_predicts_sources_of_provinces_it_never_saw(refs, batches):
    cities, freight, params = refs
    costs = FreightCosts(freight.matrix, params)
    provinces = np.array([code[:2] for code in costs.codes])
    observed = observed_batches(batches, costs.codes)
    gains = []
    for province in ("15", "36", "50", "65"):
        kernels = fit_kernels(
            [r for r in batches if r.target_adcode[:2] != province], cities, costs
        )
        held_out = {s: o * (provinces == province) for s, o in observed.items()}
        total = sum(o.sum() for o in held_out.values())
        score = sum(
            o.sum() * mean_log_share(o, source_shares(kernels[s], costs.haul(s).cost, costs.codes))
            for s, o in held_out.items()
            if o.any()
        )
        gains.append(score / total + math.log(len(costs.codes) - 1))
    assert min(gains) > 0.6 and np.mean(gains) > 1.0


def test_destination_replay_hides_report_level_and_same_day_shipments(report, refs):
    event = activate(report)
    event.supply_chain_level = "L2"
    event.foods = [event.foods[0]]
    event.explicit_destinations = [refs[0]["140100"].location()]
    first = event.media_sources[0].published_at
    shipment = LogisticsFlowRecord(
        origin_adcode="230100",
        target_adcode="140100",
        storage="frozen",
        volume_tons=10_000,
        observed_date=first,
    )
    hidden = replay_destinations([event], [shipment], *refs)
    nationwide = event.model_copy(update={"supply_chain_level": "L4"})
    assert hidden == replay_destinations([nationwide], [], *refs)
    previous = shipment.model_copy(update={"observed_date": first - timedelta(days=1)})
    earlier = replay_destinations([event], [previous], *refs)
    assert hidden["unseen_province_pairs"] == 1 and earlier["unseen_province_pairs"] == 0
    assert earlier["exposure_percentile"] != hidden["exposure_percentile"]


def test_published_kernels_come_from_the_published_batches(refs, batches):
    cities, freight, params = refs
    fitted = fit_kernels(batches, cities, FreightCosts(freight.matrix, params))
    for storage, kernel in freight.kernels.items():
        assert fitted[storage].cost_elasticity == pytest.approx(kernel.cost_elasticity, abs=0.02)
        assert fitted[storage].cross_province_elasticity == pytest.approx(
            kernel.cross_province_elasticity, abs=0.02
        )
        assert fitted[storage].home_bias == pytest.approx(kernel.home_bias, abs=0.02)
        for code, value in kernel.log_supply.items():
            assert fitted[storage].log_supply[code] == pytest.approx(value, abs=0.05)


def test_arrival_probability_matches_real_cross_city_batches(refs, batches):
    net = Network(*refs)
    pairs = []
    for storage in ("chilled", "perishable", "durable"):
        sent = observed_batches(batches, net.codes)[storage]
        for i in np.flatnonzero(sent.sum(axis=1)):
            effort = sent.sum(axis=0) - sent[i]
            effort[i] = 0.0
            expected = net._flow(storage).import_share[i] * effort
            expected *= sent[i].sum() / max(float(expected.sum()), 1e-9)
            pairs += [(x, sent[i, j] > 0) for j, x in enumerate(expected) if effort[j] > 0]
    clustering = refs[2].shipment_clustering
    for low, high in ((0.5, 1.0), (1.0, 2.0), (2.0, 5.0), (5.0, 20.0)):
        band = [(x, hit) for x, hit in pairs if low <= x < high]
        predicted = np.mean([arrival_probability(x, clustering) for x, _ in band])
        assert len(band) >= 50
        assert predicted == pytest.approx(np.mean([hit for _, hit in band]), abs=0.12)


def test_accessibility_ranks_the_central_plains_above_the_frontier():
    rows = (REF / "city_accessibility.csv").read_text(encoding="utf-8").splitlines()
    fields = rows[0].split(",")
    table = {(r := dict(zip(fields, row.split(","), strict=True)))["adcode"]: r for row in rows[1:]}
    assert len(table) == 340
    for storage in ("ambient", "chilled"):
        potential = {c: float(r[f"{storage}_potential"]) for c, r in table.items()}
        assert potential["410100"] > potential["110000"] > potential["230100"] > potential["650100"]
        assert all(
            int(r[f"{storage}_reach_12h"]) <= int(r[f"{storage}_reach_24h"]) for r in table.values()
        )
    assert json.loads((REF / "freight_matrix.json").read_bytes())["codes"] == sorted(table)


def test_fitted_kernels_recover_known_costs_and_transit_times(refs):
    cities, freight, params = refs
    rng = np.random.default_rng(7)
    truth = freight.kernels["frozen"].model_copy(update={"cost_elasticity": 2.4, "home_bias": 0.5})
    costs = FreightCosts(freight.matrix, params)
    haul = costs.haul("frozen")
    shares = source_shares(truth, haul.cost, costs.codes)
    flows = [
        LogisticsFlowRecord(
            origin_adcode=costs.codes[i],
            target_adcode=costs.codes[j],
            storage="frozen",
            volume_tons=float(count),
            mean_transit_days=1.5 * float(haul.days[i, j]),
        )
        for j in range(0, len(costs.codes), 8)
        for i, count in enumerate(rng.multinomial(400, shares[:, j]))
        if count
    ]
    fitted = fit_kernels(flows, cities, costs)
    assert fitted["frozen"].cost_elasticity == pytest.approx(2.4, abs=0.25)
    assert fitted["frozen"].home_bias == pytest.approx(0.5, abs=0.25)
    assert fitted["frozen"].transit_scale == pytest.approx(1.5, abs=0.05)
    assert fitted["ambient"].transit_scale == 1.0
    assert fitted["ambient"].log_supply.keys() == cities.keys()


def test_kernel_fit_ignores_shipments_after_the_cutoff(refs, now):
    cities, freight, params = refs
    cutoff = now.date() - timedelta(days=1)
    costs = FreightCosts(freight.matrix, params)
    future = LogisticsFlowRecord(
        origin_adcode="230100",
        target_adcode="220100",
        storage="frozen",
        volume_tons=10000,
        mean_transit_days=40.0,
        observed_date=now.date(),
    )
    observed = future.model_copy(update={"observed_date": cutoff, "origin_adcode": "210100"})
    assert fit_kernels([future], cities, costs, as_of=cutoff) == fit_kernels(
        [], cities, costs, as_of=cutoff
    )
    assert fit_kernels([observed, future], cities, costs, as_of=cutoff) == fit_kernels(
        [observed], cities, costs
    )


def test_secondary_redistribution_toggle_suppresses_l2_spill(refs, report):
    cities, freight, params = refs
    report.supply_chain_level = "L3"
    report.origin_location = cities["230100"].location()
    report.explicit_destinations = [cities["371300"].location()]
    report.foods = [Food(name="冻猪肉", mention="冻猪肉", storage="frozen")]
    event = activate(report)

    with_sec = Network(cities, freight, params).spread(event, "frozen")
    no_sec_params = params.model_copy(update={"secondary_redistribution": False})
    without_sec = Network(cities, freight, no_sec_params).spread(event, "frozen")
    assert set(without_sec) <= set(with_sec)
    assert len(with_sec) > len(without_sec) or any(
        with_sec[c].transfer_weight > without_sec[c].transfer_weight
        for c in without_sec
        if c not in ("230100", "371300")
    )
