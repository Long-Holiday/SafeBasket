from datetime import timedelta

import networkx as nx
import numpy as np
import pytest

from safebasket.contracts.calibration import (
    CalibrationArtifact,
    CategoryCalibration,
    EdgeCalibration,
)
from safebasket.contracts.reference import FOODS
from safebasket.extract.evidence import confirmed_no_distribution
from safebasket.model.graph_diffusion import Network, bounded_routes
from safebasket.model.impulse_curve import impulse
from safebasket.model.risk_fusion import Forecast, fuse, percentages
from safebasket.state.deduplicator import activate, aggregate


def test_bounded_optimum_is_not_filtered_unbounded_optimum(refs):
    graph = nx.DiGraph()
    for a, b in zip("abcd", "bcde", strict=True):
        graph.add_edge(a, b, cost=0.1, days=1, km=100)
    graph.add_edge("a", "d", cost=2, days=0.5, km=181)
    graph.add_edge("a", "e", cost=4, days=0.25, km=400)
    rules = refs[2].supply_levels
    best = bounded_routes(graph, "a", rules["L3"])
    assert best["e"].nodes == ("a", "d", "e") and best["e"].days == 1.5
    assert set(bounded_routes(graph, "a", rules["L2"])) == {"a", "b"}


def test_space_time_and_seizure_invariants(report, refs, now):
    event = activate(report)
    network = Network(*refs)
    routes = network.spread(event, "frozen_pork")
    local, dest = routes["230100"], routes["140100"]
    assert dest.relation == "explicit_destination" and dest.transfer_weight >= 0.72
    assert len(dest.path_cities) <= 4 and dest.estimated_transit_days > 0

    def curve(e, food):
        return impulse(e, food, [local, dest], refs[2], now.date())

    frozen = curve(event, "frozen_pork")
    fresh = curve(event, "fresh_pork")
    unseized = curve(event.model_copy(update={"is_seized_or_recalled": False}), "frozen_pork")
    assert not frozen[:, :10].any()
    assert frozen[1].argmax() > frozen[0].argmax()
    assert frozen[1, -1] > fresh[1, -1]
    np.testing.assert_array_equal(frozen[:, :12], unseized[:, :12])
    assert np.all(frozen[:, 12:] < unseized[:, 12:])
    np.testing.assert_allclose(frozen[:, 16] / unseized[:, 16], 0.56)
    event.supply_chain_level = "L1"
    assert list(network.spread(event, "frozen_pork")) == ["230100"]


def test_noisy_or_numerical_stability_and_attribution():
    values = np.array([[0, 0.2, 1e-24, 0.96], [0, 0.5, 2e-24, 0.96]])
    scores, shares = fuse(values)
    assert scores[1] == pytest.approx(60) and scores[2] > 0
    assert (scores >= values.max(axis=0) * 100 - 1e-12).all() and (scores <= 100).all()
    np.testing.assert_allclose(shares.sum(axis=0), [0, 1, 1, 1])
    np.testing.assert_allclose(shares[:, 1], -np.log([0.8, 0.5]) / -np.log(0.4))
    assert percentages(np.array([1 / 3] * 3)) == [34, 33, 33]


def test_ttl_retains_only_significant_tail(report, refs):
    today = report.incident_date + timedelta(days=61)
    forecast = Forecast(*refs, today)
    event = activate(report)
    event.is_seized_or_recalled = False
    assert aggregate([event], [], set(), today, forecast.significant_today) == [event]
    event.food_categories = ["fresh_pork"]
    assert not aggregate([event], [], set(), today, forecast.significant_today)


def test_no_market_exposure_requires_explicit_same_batch_evidence(report, article, refs, now):
    report.explicit_destinations = []
    report.food_categories = ["frozen_pork"]
    report.specific_foods = ["冻猪排"]
    article.body = "涉事批次冻猪排全部封存，已作无害化处理，未流入市场。"
    report.confirmed_no_distribution = confirmed_no_distribution(article, report)
    event = activate(report)
    forecast = Forecast(*refs, now.date())
    assert event.confirmed_no_distribution and not list(forecast.impacts(event))
    mixed = report.model_copy(update={"food_categories": ["frozen_pork", "fresh_pork"]})
    assert not confirmed_no_distribution(article, mixed)
    for body in (
        "涉事冻猪排部分已售，剩余全部封存，未流入市场。",
        "涉事冻猪排全部封存，防止流入市场。",
        "同一仓库内的鱼虾已全部封存，未流入市场。",
    ):
        article.body = body
        assert not confirmed_no_distribution(article, report)
    update = report.model_copy(
        update={
            "confirmed_no_distribution": False,
            "explicit_destinations": [refs[0]["140100"].location()],
        }
    )
    assert list(forecast.impacts(activate(update, event)))


def test_multipath_flux_conservation_and_parallel_corridors(report, refs):
    cities, edges, params = refs
    net = Network(cities, edges, params)
    event = activate(report)
    for food in ("frozen_pork", "fresh_pork"):
        multi = net.multipath("230100", food, "L3")
        flow = net._flow(food)
        for code, (hit, mean_d, var_d) in multi.items():
            r_loc = flow.local_retention[net.index[code]]
            assert 0.0 < hit <= 1.0 - r_loc + 1e-12
            assert mean_d > 0.0 and var_d >= 0.0
        sp = net.spread(event, food)
        assert "140100" in sp and sp["140100"].relation == "explicit_destination"

    sub_codes = ["110000", "120000", "130100", "130200"]
    sub_cities = {c: cities[c] for c in sub_codes}
    from safebasket.contracts.reference import Edge

    sub_edges = [
        Edge(source="110000", target="120000", km=100, days=1.0),
        Edge(source="110000", target="130100", km=100, days=2.0),
        Edge(source="120000", target="130200", km=100, days=1.0),
        Edge(source="130100", target="130200", km=100, days=2.0),
    ]
    sub_net = Network(sub_cities, sub_edges, params)
    hit, mean_d, var_d = sub_net.multipath("110000", "frozen_pork", "L3")["130200"]
    single = sub_net.paths("110000", "frozen_pork", "L3")["130200"]
    import math

    assert hit > math.exp(-single.cost)
    assert 2.0 < mean_d < 4.0 and var_d > 0.0

    cal = CalibrationArtifact(
        fitted_at=report.incident_date,
        data_source_note="test",
        categories={
            f: CategoryCalibration(
                national_rate=0.02,
                province_strength=50.0,
                city_strength=50.0,
                logistics_prior_tons=100.0,
            )
            for f in FOODS
        },
        logistics_edges=[
            EdgeCalibration(
                source="230100",
                target="440100",
                food_category="frozen_pork",
                observed_tons=50_000.0,
                mean_transit_days=3.0,
            )
        ],
    )
    cal_net = Network(cities, edges, params, cal)
    assert (
        cal_net.multipath("230100", "frozen_pork", "L3")["440100"][0]
        > net.multipath("230100", "frozen_pork", "L3").get("440100", (0.0, 0.0, 0.0))[0]
    )


def test_renewal_convolution_broadens_with_transit_variance(report, refs, now):
    event = activate(report)
    event.is_seized_or_recalled = False
    routes = list(Network(*refs).spread(event, "frozen_pork").values())[:2]
    low_var = impulse(
        event, "frozen_pork", routes, refs[2], now.date(), transit_variances=[0.0, 0.0]
    )
    high_var = impulse(
        event, "frozen_pork", routes, refs[2], now.date(), transit_variances=[0.0, 6.0]
    )
    np.testing.assert_allclose(low_var[0], high_var[0])
    assert high_var[1].max() < low_var[1].max()
