from datetime import timedelta

import networkx as nx
import numpy as np
import pytest

from safebasket.contracts.calibration import (
    CalibrationArtifact,
    EdgeCalibration,
    StorageCalibration,
)
from safebasket.contracts.event import Food, Source
from safebasket.contracts.reference import STORAGES, Parameters
from safebasket.extract.evidence import confirmed_no_distribution
from safebasket.model.graph_diffusion import Network, bounded_routes
from safebasket.model.impulse_curve import impulse, media_coverage_score
from safebasket.model.risk_fusion import Forecast, fuse, percentages
from safebasket.state.deduplicator import activate, aggregate


def test_bounded_optimum_is_not_filtered_unbounded_optimum(refs):
    graph = nx.DiGraph()
    for a, b in zip("abcd", "bcde", strict=True):
        graph.add_edge(a, b, cost=0.1, days=1, km=100)
    graph.add_edge("a", "d", cost=2, days=0.5, km=int(refs[2].supply_levels["L2"].max_km) + 1)
    graph.add_edge("a", "e", cost=4, days=0.25, km=400)
    rules = refs[2].supply_levels
    best = bounded_routes(graph, "a", rules["L3"])
    assert best["e"].nodes == ("a", "d", "e") and best["e"].days == 1.5
    assert set(bounded_routes(graph, "a", rules["L2"])) == {"a", "b"}


def test_space_time_and_seizure_invariants(report, refs, now):
    event = activate(report)
    network = Network(*refs)
    routes = network.spread(event, "frozen")
    local, dest = routes["230100"], routes["140100"]
    assert dest.relation == "explicit_destination" and dest.transfer_weight >= 0.72
    assert len(dest.path_cities) <= 4 and dest.estimated_transit_days > 0

    def curve(e, storage):
        return impulse(e, storage, [local, dest], refs[2], now.date())

    frozen = curve(event, "frozen")
    fresh = curve(event, "chilled")
    unseized = curve(event.model_copy(update={"is_seized_or_recalled": False}), "frozen")
    assert not frozen[:, :10].any()
    assert frozen[1].argmax() > frozen[0].argmax()
    assert frozen[1, -1] > fresh[1, -1]
    np.testing.assert_array_equal(frozen[:, :12], unseized[:, :12])
    assert np.all(frozen[:, 12:] < unseized[:, 12:])
    np.testing.assert_allclose(frozen[:, 16] / unseized[:, 16], 0.56)
    event.supply_chain_level = "L1"
    assert list(network.spread(event, "frozen")) == ["230100"]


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
    event.foods = event.foods[1:]
    assert not aggregate([event], [], set(), today, forecast.significant_today)


def test_no_market_exposure_requires_explicit_same_batch_evidence(report, article, refs, now):
    report.explicit_destinations = []
    report.foods = [Food(name="冻猪肉", mention="冻猪排", storage="frozen")]
    article.body = "涉事批次冻猪排全部封存，已作无害化处理，未流入市场。"
    report.confirmed_no_distribution = confirmed_no_distribution(article, report)
    event = activate(report)
    forecast = Forecast(*refs, now.date())
    assert event.confirmed_no_distribution and not list(forecast.impacts(event))
    fresh = Food(name="鲜猪肉", mention="白条猪", storage="chilled")
    mixed = report.model_copy(update={"foods": [*report.foods, fresh]})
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
    for storage in ("frozen", "chilled"):
        multi = net.multipath("230100", storage, "L3")
        flow = net._flow(storage)
        for code, (hit, mean_d, var_d) in multi.items():
            r_loc = flow.local_retention[net.index[code]]
            assert 0.0 < hit <= 1.0 - r_loc + 1e-12
            assert mean_d > 0.0 and var_d >= 0.0
        sp = net.spread(event, storage)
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
    hit, mean_d, var_d = sub_net.multipath("110000", "frozen", "L3")["130200"]
    single = sub_net.paths("110000", "frozen", "L3")["130200"]
    import math

    assert hit > math.exp(-single.cost)
    assert 2.0 < mean_d < 4.0 and var_d > 0.0

    cal = CalibrationArtifact(
        fitted_at=report.incident_date,
        data_source_note="test",
        storages={
            f: StorageCalibration(
                national_rate=0.02,
                province_strength=50.0,
                city_strength=50.0,
                logistics_prior_tons=100.0,
            )
            for f in STORAGES
        },
        logistics_edges=[
            EdgeCalibration(
                source="230100",
                target="440100",
                storage="frozen",
                observed_tons=50_000.0,
                mean_transit_days=3.0,
            )
        ],
    )
    cal_net = Network(cities, edges, params, cal)
    assert (
        cal_net.multipath("230100", "frozen", "L3")["440100"][0]
        > net.multipath("230100", "frozen", "L3").get("440100", (0.0, 0.0, 0.0))[0]
    )


def test_any_food_is_forecast_through_its_storage_parameters(report, refs, now):
    report.foods = [Food(name=f"新食材{s}", mention=s, storage=s) for s in STORAGES]
    results = Forecast(*refs, now.date()).compute([activate(report)])
    origin = next(series for city, series, _ in results if city.adcode == "230100")
    assert origin.keys() == {food.name for food in report.foods}
    assert len({tuple(curve.scores) for curve in origin.values()}) == len(STORAGES)


def test_renewal_convolution_broadens_with_transit_variance(report, refs, now):
    event = activate(report)
    event.is_seized_or_recalled = False
    routes = list(Network(*refs).spread(event, "frozen").values())[:2]
    low_var = impulse(event, "frozen", routes, refs[2], now.date(), transit_variances=[0.0, 0.0])
    high_var = impulse(event, "frozen", routes, refs[2], now.date(), transit_variances=[0.0, 6.0])
    np.testing.assert_allclose(low_var[0], high_var[0])
    assert high_var[1].max() < low_var[1].max()


def test_parameter_monotonicity_hub_l2_coverage_and_ambient_distinct(report, refs, now):
    cities, edges, params = refs
    bad_sev = params.model_dump()
    bad_sev["severity_base"][3] = bad_sev["severity_base"][2]
    with pytest.raises(ValueError, match="severity_base"):
        Parameters.model_validate(bad_sev)

    bad_hl = params.model_dump()
    bad_hl["storages"]["frozen"]["seizure_half_life_days"]["L4"] = 1.0
    with pytest.raises(ValueError, match="seizure_half_life_days"):
        Parameters.model_validate(bad_hl)

    l2_km = params.supply_levels["L2"].max_km
    assert l2_km is not None
    hubs = {code for code, city in cities.items() if city.hub}
    reachable_hubs = {e.source for e in edges if e.km <= l2_km and e.source in hubs}
    assert reachable_hubs == hubs

    net = Network(cities, edges, params)
    event = activate(report)
    assert set(net.spread(event, "ambient")) != set(net.spread(event, "frozen"))
    local = [net.spread(event, "frozen")["230100"]]
    day = now.date() + timedelta(days=40)
    amb = impulse(event, "ambient", local, params, day)[0, 14]
    frz = impulse(event, "frozen", local, params, day)[0, 14]
    assert amb > frz


def test_media_coverage_scale_monotonic_and_resists_single_source_spam(report, refs, now):
    params = refs[2]
    d0 = report.incident_date
    cfg = params.media_coverage
    single_self = [Source(media="自媒体A", url="https://example.org/s0", published_at=d0)]
    spam_self = [
        Source(media="自媒体A", url=f"https://example.org/sp{i}", published_at=d0) for i in range(5)
    ]
    distinct_plain = [
        Source(media=f"都市报{i}", url=f"https://example.org/p{i}", published_at=d0)
        for i in range(5)
    ]
    sustained_central = [
        Source(
            media="央视新闻" if i % 2 == 0 else "新华社",
            url=f"https://example.org/c{i}",
            published_at=d0 + timedelta(days=i),
        )
        for i in range(5)
    ]
    s1 = media_coverage_score(single_self, cfg)
    s_spam = media_coverage_score(spam_self, cfg)
    s_dist = media_coverage_score(distinct_plain, cfg)
    s_cent = media_coverage_score(sustained_central, cfg)
    assert s1 < s_spam < s_dist < s_cent

    local = [Network(*refs).spread(activate(report), "frozen")["230100"]]

    def peak(sources, sev=5):
        rep = report.model_copy(
            update={
                "media_sources": sources,
                "hazard_severity": sev,
                "is_seized_or_recalled": False,
            }
        )
        return float(impulse(activate(rep), "frozen", local, params, now.date())[0].max())

    assert peak(single_self) < peak(spam_self) < peak(distinct_plain) < peak(sustained_central)
