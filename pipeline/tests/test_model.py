import math
from datetime import date, timedelta

import numpy as np
import pytest
from scipy.special import gammainc

from safebasket.contracts.calibration import InspectionRecord
from safebasket.contracts.event import (
    TIERS,
    UNKNOWN_VOLUME_TIERS,
    Food,
    Report,
    Source,
    Tier,
    volume_scale,
)
from safebasket.contracts.output import TODAY
from safebasket.contracts.reference import LEVELS, NATION, STORAGES, Parameters
from safebasket.extract.evidence import confirmed_no_distribution
from safebasket.model.graph_diffusion import Network
from safebasket.model.hazard import as_of_events, prepare_terms, raw_hazards_for_records
from safebasket.model.impulse_curve import (
    effective_seizure_half_life,
    event_signal,
    event_strength,
    impulse,
    media_coverage_score,
    pre_exposure_window,
    renewal_psi_batch,
)
from safebasket.model.risk_fusion import EXPLANATION_SCORE_FLOOR, Forecast, fuse, percentages
from safebasket.publish.emitter import band, reach_of
from safebasket.state.deduplicator import activate, aggregate


def test_space_time_and_seizure_invariants(report, refs, now):
    event = activate(report)
    network = Network(*refs)
    routes = network.spread(event, "frozen")
    local, dest = routes["230100"], routes["140100"]
    assert dest.relation == "explicit_destination"
    assert dest.transfer_weight >= refs[2].supply_levels["L3"].explicit_floor
    assert len(dest.path_cities) <= 4 and dest.estimated_transit_days > 0

    def curve(e, storage):
        return impulse(e, storage, [local, dest], refs[2], now.date())

    frozen = curve(event, "frozen")
    fresh = curve(event, "chilled")
    unseized = curve(event.model_copy(update={"is_seized_or_recalled": False}), "frozen")
    w_pre = pre_exposure_window(event, "frozen", refs[2])
    zero_before = 9 - math.ceil(w_pre) + 1
    assert not frozen[:, :zero_before].any()
    assert frozen[0, 9] > frozen[0, 6] > 0
    assert frozen[1].argmax() > frozen[0].argmax()
    assert frozen[1, -1] > fresh[1, -1]
    np.testing.assert_array_equal(frozen[:, :12], unseized[:, :12])
    assert np.all(frozen[0, 12:] < unseized[0, 12:])
    np.testing.assert_array_equal(frozen[1], unseized[1])
    floor = refs[2].storages["frozen"].seizure_residual_floor["L3"]
    half_life = effective_seizure_half_life(event, "frozen", refs[2])
    expected_ratio = floor + (1.0 - floor) * (2.0 ** (-5.0 / half_life))
    np.testing.assert_allclose(frozen[0, 16] / unseized[0, 16], expected_ratio)
    event.supply_chain_level = "L1"
    assert list(network.spread(event, "frozen")) == ["230100"]


def test_destination_control_is_sourced_dated_and_city_specific(report, refs, now):
    day = now.date()
    early = activate(report)
    source = Source(
        media="市监局", url="https://example.org/recall", published_at=day + timedelta(days=1)
    )
    data = report.model_dump()
    data["destination_control_sources"] = {"140100": source.url}
    with pytest.raises(ValueError, match="dated source"):
        Report.model_validate(data)
    data["media_sources"] = [source]
    event = activate(Report.model_validate(data), early)
    assert as_of_events([event], day)[0].control_date("140100") is None
    assert event.control_date("140100") == source.published_at
    assert event.control_date("220100") is None
    net = Network(*refs)
    routes = [net.spread(event, "frozen")[code] for code in ("140100", "220100")]
    prior = impulse(
        event.model_copy(update={"destination_control_sources": {}}), "frozen", routes, refs[2], day
    )
    updated = impulse(event, "frozen", routes, refs[2], day)
    np.testing.assert_allclose(updated[1], prior[1])
    np.testing.assert_allclose(updated[0, : TODAY + 2], prior[0, : TODAY + 2])
    assert updated[0, TODAY + 2] < prior[0, TODAY + 2]
    records = [
        InspectionRecord(
            inspection_date=day + timedelta(days=2),
            adcode=code,
            storage="frozen",
            sample_count=1,
            fail_count=0,
        )
        for code in ("140100", "220100")
    ]
    terms = prepare_terms(records, "frozen", [event], net, refs[2])
    assert [row[0].seizure_elapsed for row in terms] == [1.0, None]


def test_noisy_or_numerical_stability_and_attribution():
    values = np.array([[0, 0.2, 1e-24, 0.96], [0, 0.5, 2e-24, 0.96]])
    scores, shares = fuse(values)
    assert scores[1] == pytest.approx(60) and scores[2] > 0
    assert (scores >= values.max(axis=0) * 100 - 1e-12).all() and (scores <= 100).all()
    np.testing.assert_allclose(shares.sum(axis=0), [0, 1, 1, 1])
    np.testing.assert_allclose(shares[:, 1], -np.log([0.8, 0.5]) / -np.log(0.4))
    assert percentages(np.array([1 / 3] * 3)) == [34, 33, 33]


def test_shared_inference_cannot_multiply_weak_signals_as_independent_confirmations(refs):
    exponent = refs[2].diffusion_exponent
    inferred = np.array([[0.0, 1e-24, 0.05, 0.3]] * 16)
    confirmed = np.array([[0.0, 0.0, 0.0, 0.4]])
    values = np.vstack([inferred, confirmed])
    mask = [True] * len(inferred) + [False]
    score, shares = fuse(values, inferred=mask, diffusion_exponent=exponent)
    independent, _ = fuse(values)
    expected = 100 * (1 - (1 - 0.3) ** (16**exponent) * (1 - 0.4))
    assert score[-1] == pytest.approx(expected)
    assert score[0] == 0 and 0 < score[1] < independent[1]
    assert score[2] < 30 < independent[2]
    assert (score >= 100 * values.max(axis=0)).all() and (score <= independent).all()
    np.testing.assert_allclose(shares.sum(axis=0), [0, 1, 1, 1])
    assert shares[-1, -1] == pytest.approx(math.log(0.6) / math.log1p(-expected / 100))
    reversed_score, reversed_shares = fuse(
        values[::-1], inferred=mask[::-1], diffusion_exponent=exponent
    )
    np.testing.assert_allclose(reversed_score, score)
    np.testing.assert_allclose(reversed_shares[::-1], shares)


def test_forecast_discounts_only_inferred_routes_and_attributes_distinct_batches(report, refs, now):
    batches = [activate(report.model_copy(update={"batch_id": batch})) for batch in ("A", "B")]
    forecast = Forecast(*refs, now.date())
    curves = {
        city.adcode: series["冻猪肉"]
        for city, series, _ in forecast.compute(batches)
        if "冻猪肉" in series
    }
    relations = set()
    for code, storage, impact in forecast.impacts(batches[0]):
        if storage != "frozen" or impact.values[TODAY] < 0.05:
            continue
        relation = impact.propagation.relation
        relations.add(relation)
        inferred = relation == "inferred"
        power = 2 ** refs[2].diffusion_exponent if inferred else 2
        expected = 100 * (1 - (1 - impact.values[TODAY]) ** power)
        assert curves[code].today_score == round(expected)
        reasons = curves[code].point_explanations[TODAY]
        assert {r.event_id: r.share_pct for r in reasons} == {e.event_id: 50 for e in batches}
        assert all(("合并折减" in r.reason) == inferred for r in reasons)
    assert relations == {"inferred", "local", "explicit_destination"}


def test_repeated_event_updates_are_visible_once_and_only_after_publication(report, refs, now):
    day = now.date()
    original = activate(report.model_copy(update={"explicit_destinations": []}))
    later = day + timedelta(days=2)
    update = original.model_copy(
        update={
            "media_sources": [
                Source(media="日报", url="https://example.org/late", published_at=later)
            ],
            "explicit_destinations": [refs[0]["140100"].location()],
        }
    )
    events = [original, original, update]
    assert not list(Forecast(*refs, day).impacts(update))
    assert as_of_events(events, day) == [original]
    merged = activate(update, original)
    assert as_of_events(events, later) == [merged]
    for when, observed in [(day, original), (later, merged)]:
        forecast = Forecast(*refs, when)
        assert list(forecast.compute(events)) == list(forecast.compute([observed]))

    records = [
        InspectionRecord(
            inspection_date=d, adcode="140100", storage="frozen", sample_count=5, fail_count=0
        )
        for d in (day, later)
    ]
    net = Network(*refs)
    early, late = prepare_terms(records, "frozen", events, net, refs[2])
    assert early == prepare_terms(records[:1], "frozen", [original], net, refs[2])[0]
    assert late == prepare_terms(records[1:], "frozen", [merged], net, refs[2])[0]
    assert len(late) == 1 and late[0].weight >= refs[2].supply_levels["L3"].explicit_floor


def test_ttl_retains_only_significant_tail(report, refs):
    today = report.incident_date + timedelta(days=61)
    forecast = Forecast(*refs, today)
    event = activate(report)
    event.is_seized_or_recalled = False
    assert aggregate([event], [], set(), today, forecast.significant_today) == [event]
    event.foods = event.foods[1:]
    assert aggregate([event], [], set(), today, forecast.significant_today) == [event]
    event.hazard_severity = 1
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


def test_any_food_is_forecast_through_its_storage_parameters(report, refs, now):
    report.foods = [Food(name=f"新食材{s}", mention=s, storage=s) for s in STORAGES]
    results = Forecast(*refs, now.date()).compute([activate(report)])
    origin = next(series for city, series, _ in results if city.adcode == "230100")
    assert origin.keys() == {food.name for food in report.foods}
    assert len({tuple(curve.scores) for curve in origin.values()}) == len(STORAGES)


def test_residual_only_uses_exited_signal_and_control_cannot_raise_index(report, refs, now):
    event = activate(report)
    free = event.model_copy(update={"is_seized_or_recalled": False})
    routes = Network(*refs).spread(event, "chilled")
    local, named = routes["230100"], routes["140100"]
    day = now.date()
    params = refs[2].model_copy(update={"pre_exposure_gain": 0.0})
    args = "chilled", [local, named], params, day
    controlled = event_signal(event, *args)
    untreated = event_signal(free, *args)
    age = np.arange(-TODAY, TODAY + 1) + (day - event.incident_date).days
    lag = params.supply_levels[event.supply_chain_level].dist_lag_days
    arrived = event_strength(event, "chilled", params) * gammainc(2.5, 2.5 * age.clip(0) / lag)
    rule = params.persistence
    share = rule.severity_share[event.hazard_severity] * rule.level_share[event.supply_chain_level]
    memory = share * np.exp2(-age.clip(0) / rule.half_life_days)
    np.testing.assert_allclose(untreated.unresolved[0], (arrived - untreated.physical[0]) * memory)
    for signal in (controlled, untreated):
        assert not signal.values[:, age <= 0].any()
        assert (signal.physical <= signal.values).all()
        assert (signal.values[0] <= arrived + 1e-14).all()
    np.testing.assert_array_equal(controlled.values[1], untreated.values[1])
    after = age > (event.exposure_or_seizure_date - event.incident_date).days
    np.testing.assert_array_equal(controlled.values[0, ~after], untreated.values[0, ~after])
    assert (controlled.values[0, after] < untreated.values[0, after]).all()


def test_renewal_matches_closed_form_with_exponential_shelf_life():
    shape, mean, lifetime = 2.5, 1.5, 4.0
    rate = shape / mean
    adjusted = rate - 1.0 / lifetime
    ages = np.array([0.5, 2.0, 4.0, 8.0, 12.0, 20.0])
    exact = (rate / adjusted) ** shape * np.exp(-ages / lifetime) * gammainc(shape, adjusted * ages)
    zeros = np.zeros_like(ages)
    ones = np.ones_like(ages)
    computed = renewal_psi_batch(
        age=ages,
        mean=ones * mean,
        var_path=zeros,
        hops=ones,
        beta=ones,
        lam=ones * lifetime,
        pre_exposure_days=zeros,
        pre_exposure_gain=zeros,
        seizure_elapsed=zeros,
        seizure_floor=zeros,
        seizure_half_life=ones,
    )
    np.testing.assert_allclose(computed, exact, atol=5e-5, rtol=0)


def test_renewal_convolution_broadens_with_transit_variance(report, refs, now):
    event = activate(report)
    event.is_seized_or_recalled = False
    routes = list(Network(*refs).spread(event, "frozen").values())[:2]
    low_var = impulse(event, "frozen", routes, refs[2], now.date(), transit_variances=[0.0, 0.0])
    high_var = impulse(event, "frozen", routes, refs[2], now.date(), transit_variances=[0.0, 6.0])
    np.testing.assert_allclose(low_var[0], high_var[0])
    assert high_var[1].max() < low_var[1].max()


def test_parameter_monotonicity_hub_l2_coverage_and_ambient_distinct(report, refs, now):
    cities, freight, params = refs
    bad_sev = params.model_dump()
    bad_sev["severity_base"][3] = bad_sev["severity_base"][2]
    with pytest.raises(ValueError, match="severity_base"):
        Parameters.model_validate(bad_sev)

    bad_hl = params.model_dump()
    bad_hl["storages"]["frozen"]["seizure_half_life_days"]["L4"] = 1.0
    with pytest.raises(ValueError, match="seizure_half_life_days"):
        Parameters.model_validate(bad_hl)

    net = Network(cities, freight, params)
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

    certain = activate(report.model_copy(update={"confidence": 1.0, "media_sources": single_self}))
    upper = event_strength(certain, "frozen", params)
    syndicated = certain.model_copy(update={"media_sources": sustained_central * 10})
    assert event_strength(syndicated, "frozen", params) == upper
    for confidence in (0.0, 0.1, 0.9, 0.999999):
        event = syndicated.model_copy(update={"confidence": confidence})
        assert event_strength(event, "frozen", params) <= upper
    assert event_strength(syndicated.model_copy(update={"confidence": 0.0}), "frozen", params) == 0


def test_severe_massive_l3_pork_reaches_high_risk_and_radiates(refs):
    cities, freight, params = refs
    inc = date(2026, 12, 11)
    rep = Report(
        title_concise="哈尔滨巴彦县病猪屠宰流入市场",
        incident_date=inc,
        exposure_or_seizure_date=date(2026, 12, 12),
        is_seized_or_recalled=True,
        foods=[Food(name="猪肉", mention="猪胴体", storage="chilled")],
        hazard_type="pathogen_and_spoilage",
        hazard_severity=4,
        supply_chain_level="L3",
        origin_location=cities["230100"].location(),
        explicit_destinations=[],
        involved_volume_kg=917400.0,
        volume_tier="massive_over_100t",
        plain_summary_for_elderly="测试大宗病猪肉事件。",
        confidence=0.9,
        media_sources=[
            Source(media=m, url=f"https://example.org/hb/{i}", published_at=inc + timedelta(days=i))
            for i, m in enumerate(("解放网", "搜狐", "新唐人", "香港01", "联合早报"))
        ],
    )
    event = activate(rep)
    by_code = {
        city.adcode: series["猪肉"]
        for city, series, _ in Forecast(cities, freight, params, date(2026, 12, 25)).compute(
            [event]
        )
        if "猪肉" in series
    }
    peaks = {code: max(series.scores) for code, series in by_code.items()}
    assert band(peaks["230100"]) == "high" and peaks["230100"] == max(peaks.values())
    assert by_code["230100"].scores[-1] > 0
    for neighbor in ("231200", "230600", "220100"):
        assert peaks[neighbor] >= EXPLANATION_SCORE_FLOOR
        assert peaks[neighbor] > peaks.get("440100", 0)


def test_unresolved_severe_scandal_outranks_label_fraud_after_coverage_stops(refs):
    cities, freight, params = refs
    today = date(2026, 12, 30)

    def event(name, storage, severity, level, incident, volume=None, seized=None):
        return activate(
            Report(
                title_concise=f"{name}事件",
                incident_date=incident,
                exposure_or_seizure_date=seized,
                is_seized_or_recalled=bool(seized),
                foods=[Food(name=name, mention=name, storage=storage)],
                hazard_type="test",
                hazard_severity=severity,
                supply_chain_level=level,
                origin_location=cities["230100"].location(),
                explicit_destinations=[],
                involved_volume_kg=volume,
                volume_tier="small_under_100kg",
                plain_summary_for_elderly=f"测试{name}。",
                confidence=0.9,
                media_sources=[
                    Source(media="财新网", url=f"https://example.org/{name}", published_at=incident)
                ],
            )
        )

    pork_day = date(2026, 12, 11)
    seized = date(2026, 12, 12)
    foods = {"猪肉": "chilled", "猪内脏": "perishable"}
    pork = [event(n, s, 4, "L3", pork_day, 917_400.0, seized) for n, s in foods.items()]
    rice = event("大米", "ambient", 1, "L4", date(2026, 12, 21))
    series = next(
        curves
        for city, curves, _ in Forecast(cities, freight, params, today).compute([*pork, rice])
        if city.adcode == "230100"
    )
    for food in foods:
        assert all(p > r for p, r in zip(series[food].scores, series["大米"].scores, strict=True))
        assert series[food].today_score > series["大米"].today_score

    route = [Network(*refs).spread(pork[0], "chilled")["230100"]]
    by_severity = [
        event_signal(
            pork[0].model_copy(update={"hazard_severity": s}), "chilled", route, params, today
        ).unresolved[0, TODAY:]
        for s in range(1, 6)
    ]
    assert not by_severity[0].any()
    assert all((a < b).all() for a, b in zip(by_severity, by_severity[1:], strict=False))
    assert (np.diff(series["猪肉"].scores[TODAY:]) <= 0).all()
    residual = series["猪肉"].point_explanations[TODAY][0]
    assert residual.mostly_residual
    assert "不代表该批次仍在售" in residual.reason

    bad = params.model_dump()
    bad["persistence"]["severity_share"][4] = 0.1
    with pytest.raises(ValueError, match="persistence"):
        Parameters.model_validate(bad)


def test_unreported_cities_follow_shipment_volume_not_press_coverage(report, refs):
    net = Network(*refs)
    named = refs[0]["371300"].location()
    base = activate(report.model_copy(update={"explicit_destinations": [named]}))

    def weights(tonnes):
        event = base.model_copy(update={"involved_volume_kg": tonnes * 1000.0})
        spread = net.spread(event, "chilled")
        return {
            code: spread[code].transfer_weight if code in spread else 0.0
            for code in ("371300", "110000", "140100")
        }

    small, medium, massive = weights(1), weights(100), weights(917.4)
    hits = net.reach("230100", "chilled", "L3")
    for code in ("110000", "140100"):
        assert hits[code].export_share > hits["371300"].export_share
        assert small[code] <= medium[code] < massive[code] < massive["371300"]
    assert massive["110000"] > 0.4 * massive["371300"]


def test_foreign_inspection_notice_ranks_below_returned_goods_and_diseased_pork(report, refs, now):
    cities, _, params = refs

    def event(title, name, severity, origin, volume=None):
        return activate(
            report.model_copy(
                update={
                    "title_concise": title,
                    "plain_summary_for_elderly": title,
                    "foods": [Food(name=name, mention=name, storage="frozen")],
                    "hazard_severity": severity,
                    "supply_chain_level": "L4" if origin == NATION else "L3",
                    "origin_location": origin,
                    "explicit_destinations": [],
                    "is_seized_or_recalled": False,
                    "involved_volume_kg": volume,
                }
            )
        )

    events = [
        event("韩国延长中国产冷冻鲍鱼强化检查", "冷冻鲍鱼", 2, NATION),
        event("韩国退回中国产冷冻扇贝", "冷冻扇贝", 2, NATION),
        event("哈尔滨病死猪屠宰销售案", "猪肉", 4, cities["230100"].location(), 917_400.0),
    ]
    today = {
        city.adcode: {food: curve.today_score for food, curve in series.items()}
        for city, series, _ in Forecast(*refs, now.date()).compute(events)
    }
    trucks = 917_400.0 / params.shipment_payload_kg
    sent = Network(*refs).reach("230100", "frozen", "L3")
    likely = [code for code, hit in sent.items() if trucks * hit.export_share >= 0.5]
    assert "110000" in likely
    for code in likely:
        scores = today[code]
        assert 0 < scores["冷冻鲍鱼"] < scores["冷冻扇贝"]
        assert scores["冷冻鲍鱼"] < scores["猪肉"]

    bad = params.model_dump() | {"foreign_notice_share": 0.9}
    with pytest.raises(ValueError, match="foreign_notice_share"):
        Parameters.model_validate(bad)


def test_secondary_redistribution_and_no_backtracking(report, refs):
    cities, freight, params = refs
    net = Network(cities, freight, params)
    event = activate(report)
    spread = net.spread(event, "frozen")
    taiyuan = spread["140100"]
    sec_neighbors = net.reach("140100", "frozen", "L2")
    via_taiyuan = [
        spread[code]
        for code in sec_neighbors
        if code in spread and "太原" in spread[code].path_cities and code != "140100"
    ]
    assert via_taiyuan
    for prop in via_taiyuan:
        assert prop.relation == "inferred"
        assert len(prop.path_cities) == len(set(prop.path_cities))
        assert prop.estimated_transit_days > taiyuan.estimated_transit_days

    l2_event = event.model_copy(update={"supply_chain_level": "L2"})
    l2_spread = net.spread(l2_event, "frozen")
    direct_l2 = set(net.reach("230100", "frozen", "L2"))
    explicit_codes = {d.adcode for d in event.explicit_destinations}
    for code in l2_spread:
        assert code == "230100" or code in explicit_codes or code in direct_l2

    l1_event = event.model_copy(update={"supply_chain_level": "L1"})
    assert list(net.spread(l1_event, "frozen")) == ["230100"]


def test_scale_severity_monotonicity_and_minor_l2_bounded(report, refs):
    cities, freight, params = refs
    bad_spill = params.model_dump()
    bad_spill["severity_spill_multiplier"][4] = 0.90
    with pytest.raises(ValueError, match="severity_spill_multiplier"):
        Parameters.model_validate(bad_spill)

    net = Network(cities, freight, params)
    base_ev = activate(
        report.model_copy(
            update={
                "explicit_destinations": [],
                "hazard_severity": 3,
                "involved_volume_kg": 50.0,
                "volume_tier": "small_under_100kg",
            }
        )
    )
    high_vol = base_ev.model_copy(
        update={"involved_volume_kg": 900_000.0, "volume_tier": "massive_over_100t"}
    )
    high_sev = base_ev.model_copy(update={"hazard_severity": 5})
    sp_base = net.spread(base_ev, "chilled")
    sp_vol = net.spread(high_vol, "chilled")
    sp_sev = net.spread(high_sev, "chilled")
    assert sp_vol["231200"].transfer_weight > sp_base["231200"].transfer_weight
    assert sp_sev["231200"].transfer_weight > sp_base["231200"].transfer_weight
    assert effective_seizure_half_life(high_vol, "chilled", params) > effective_seizure_half_life(
        base_ev, "chilled", params
    )

    minor_l2 = activate(
        Report(
            title_concise="临沂抽检不合格",
            incident_date=date(2026, 12, 17),
            exposure_or_seizure_date=None,
            is_seized_or_recalled=False,
            foods=[Food(name="杂粮煎饼", mention="煎饼", storage="ambient")],
            hazard_type="residue",
            hazard_severity=3,
            supply_chain_level="L2",
            origin_location=cities["371300"].location(),
            explicit_destinations=[],
            involved_volume_kg=None,
            volume_tier="small_under_100kg",
            plain_summary_for_elderly="测试小规模 L2 事件。",
            confidence=0.95,
            media_sources=[
                Source(
                    media="凤凰网",
                    url="https://example.org/minor-l2",
                    published_at=date(2026, 12, 23),
                )
            ],
        )
    )
    for city, series, _ in Forecast(cities, freight, params, date(2026, 12, 30)).compute(
        [minor_l2]
    ):
        if city.adcode != "371300" and "杂粮煎饼" in series:
            assert band(max(series["杂粮煎饼"].scores)) == "low"


def test_attribution_floor_and_calibration_parity(report, refs):
    cities, freight, params = refs
    inc = date(2026, 12, 11)
    event = activate(
        report.model_copy(
            update={
                "incident_date": inc,
                "exposure_or_seizure_date": date(2026, 12, 12),
                "is_seized_or_recalled": True,
                "foods": [Food(name="猪肉", mention="猪肉", storage="chilled")],
                "explicit_destinations": [],
                "involved_volume_kg": 917400.0,
                "volume_tier": "massive_over_100t",
                "media_sources": [
                    Source(
                        media=m,
                        url=f"https://example.org/par/{i}",
                        published_at=inc + timedelta(days=i),
                    )
                    for i, m in enumerate(("解放网", "搜狐", "新唐人", "香港01", "联合早报"))
                ],
            }
        )
    )
    low_band_attributed = []
    for city, series, traces in Forecast(cities, freight, params, date(2026, 12, 18)).compute(
        [event]
    ):
        curve = series.get("猪肉")
        if (
            curve
            and curve.today_score >= EXPLANATION_SCORE_FLOOR
            and band(curve.today_score) == "low"
        ):
            assert curve.point_explanations.get(TODAY)
            assert event.event_id in traces
            assert event.event_id in reach_of(city.adcode, series, traces)
            low_band_attributed.append(city.adcode)
    assert low_band_attributed

    net = Network(cities, freight, params)
    for seized in (True, False):
        ev = activate(
            report.model_copy(
                update={
                    "is_seized_or_recalled": seized,
                    "exposure_or_seizure_date": report.incident_date + timedelta(days=2)
                    if seized
                    else None,
                    "media_sources": [
                        Source(
                            media="央视新闻",
                            url="https://example.org/par-causal",
                            published_at=report.incident_date,
                        )
                    ],
                }
            )
        )
        for day_offset in (0, 7):
            check_day = ev.incident_date + timedelta(days=day_offset)
            for st in ("chilled", "frozen"):
                spread = net.spread_with_variance(ev, st)
                recs = [
                    InspectionRecord(
                        inspection_date=check_day,
                        adcode=code,
                        storage=st,
                        sample_count=10,
                        fail_count=0,
                    )
                    for code in list(spread)[:5]
                ]
                terms = prepare_terms(recs, st, [ev], net, params)
                h_cal = raw_hazards_for_records(
                    terms, 1.0, 1.0, params.media_coverage.prior_elasticity
                )
                routes = [spread[r.adcode].propagation for r in recs]
                variances = [spread[r.adcode].transit_variance for r in recs]
                p_inf = impulse(ev, st, routes, params, check_day, transit_variances=variances)[
                    :, TODAY
                ]
                np.testing.assert_allclose(h_cal, -np.log1p(-p_inf), atol=1e-10)


def test_pre_exposure_accumulation_invariants(report, refs, now):
    cities, freight, params = refs
    bad_pre = params.model_dump()
    bad_pre["supply_levels"]["L4"]["pre_exposure_days"] = 1.0
    with pytest.raises(ValueError, match="pre_exposure_days"):
        Parameters.model_validate(bad_pre)

    event = activate(report)
    local_route = [Network(cities, freight, params).spread(event, "frozen")["230100"]]
    no_pre = params.model_copy(update={"pre_exposure_gain": 0.0})
    small_ev = event.model_copy(
        update={
            "supply_chain_level": "L2",
            "involved_volume_kg": 50.0,
            "volume_tier": "small_under_100kg",
            "is_seized_or_recalled": False,
        }
    )
    large_ev = small_ev.model_copy(
        update={
            "supply_chain_level": "L3",
            "involved_volume_kg": 900_000.0,
            "volume_tier": "massive_over_100t",
        }
    )
    zero_curve = impulse(large_ev, "frozen", local_route, no_pre, now.date())[0]
    small_curve = impulse(small_ev, "frozen", local_route, params, now.date())[0]
    large_curve = impulse(large_ev, "frozen", local_route, params, now.date())[0]
    assert not zero_curve[:10].any()
    assert large_curve[9] > small_curve[9] > zero_curve[9] == 0.0
    assert large_curve.max() > zero_curve.max()


def test_unknown_volume_follows_supply_level_but_reported_volume_wins():
    small: Tier = "small_under_100kg"
    unknown = [volume_scale(None, small, level) for level in LEVELS]
    assert unknown == [TIERS[UNKNOWN_VOLUME_TIERS[level]] for level in LEVELS]
    assert unknown == sorted(unknown) and unknown[0] < unknown[1] < unknown[2]
    assert volume_scale(None, "massive_over_100t", "L1") == TIERS["massive_over_100t"]
    assert len({volume_scale(50.0, small, level) for level in LEVELS}) == 1


@pytest.mark.parametrize("storage", STORAGES)
def test_severity_decides_the_band_of_a_single_shop_with_one_report(report, refs, now, storage):
    day = now.date()
    source = Source(media="凤凰网", url="https://example.org/shop", published_at=day)
    shop = activate(
        report.model_copy(
            update={
                "supply_chain_level": "L1",
                "explicit_destinations": [],
                "is_seized_or_recalled": False,
                "exposure_or_seizure_date": None,
                "involved_volume_kg": None,
                "volume_tier": "small_under_100kg",
                "incident_date": day,
                "media_sources": [source],
            }
        )
    )
    route = Network(*refs).spread(shop, storage)["230100"]
    peaks = [
        round(
            100
            * impulse(
                shop.model_copy(update={"hazard_severity": severity}),
                storage,
                [route],
                refs[2],
                day,
            ).max()
        )
        for severity in range(1, 6)
    ]
    assert peaks == sorted(set(peaks))
    assert [band(peaks[s - 1]) for s in (1, 2, 4, 5)] == ["low", "low", "medium", "medium"]
