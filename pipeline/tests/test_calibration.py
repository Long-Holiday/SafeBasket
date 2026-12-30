import json
from datetime import date, timedelta

import numpy as np
import pytest
from pydantic import TypeAdapter

from safebasket.cli import parser, run
from safebasket.contracts.calibration import (
    BaselinePosterior,
    BetaCalibratorParams,
    InspectionRecord,
    LogisticsFlowRecord,
    StorageCalibration,
)
from safebasket.contracts.event import ActiveEvent, Food, Report, Source
from safebasket.contracts.output import CityRiskPayload, MetaPayload
from safebasket.model.calibration import (
    _estimate_outbound,
    _fit_weighted_eb,
    _prior_flow_matrix,
    _weighted_kl,
    as_of_events,
    calibrate_logistics,
    evaluate_predictions,
    fit_beta_calibration,
    fit_calibration,
    fit_empirical_bayes,
    rolling_origin_evaluate,
)
from safebasket.model.graph_diffusion import Network
from safebasket.model.impulse_curve import impulse
from safebasket.model.risk_fusion import Impact, beta_calibrate, lookup_baseline, series_for
from safebasket.state.deduplicator import activate


def test_as_of_events_is_strictly_causal(report):
    d0 = report.incident_date
    report.media_sources = [
        Source(
            media="地市报", url="https://example.org/early", published_at=d0 + timedelta(days=1)
        ),
        Source(
            media="央视新闻", url="https://example.org/late", published_at=d0 + timedelta(days=4)
        ),
    ]
    report.is_seized_or_recalled = True
    report.exposure_or_seizure_date = d0 + timedelta(days=3)
    report.confirmed_no_distribution = False
    event = activate(report)

    assert as_of_events([event], d0) == []
    (mid,) = as_of_events([event], d0 + timedelta(days=2))
    assert not mid.is_seized_or_recalled and mid.exposure_or_seizure_date is None
    assert len(mid.media_sources) == 1 and mid.scale < event.scale
    (full,) = as_of_events([event], d0 + timedelta(days=5))
    assert full.is_seized_or_recalled and len(full.media_sources) == 2

    nd_rep = report.model_copy(
        update={"explicit_destinations": [], "confirmed_no_distribution": True}
    )
    (censored,) = as_of_events([activate(nd_rep)], d0 + timedelta(days=2))
    assert not censored.is_seized_or_recalled and not censored.confirmed_no_distribution


def test_zero_calibration_coefficient_does_not_hide_reported_exposure(report, refs):
    event = activate(report)
    route = Network(*refs).spread(event, "frozen")["140100"]
    fitted = StorageCalibration(
        national_rate=0.01, province_strength=50, city_strength=50, event_hazard_scale=0.0
    )
    traces = {}
    impacts = [Impact(event, route, np.full(29, 0.4))]
    unsupported = series_for(impacts, "冻猪肉", {}, "140100", event.incident_date, fitted)
    assert unsupported.today_score == 40 and unsupported.calibrated_fail_prob is None
    fitted.city_baselines["140100"] = BaselinePosterior(alpha=2, beta=98)
    series = series_for(impacts, "冻猪肉", traces, "140100", event.incident_date, fitted)
    assert series.calibrated_fail_prob == pytest.approx(0.02)
    assert series.calibrated_fail_prob == pytest.approx(series.baseline_fail_prob)
    assert series.today_score == 40 and event.event_id in traces
    assert "缺少当地处置确认" in series.point_explanations[14][0].reason


def test_inner_fold_cannot_inherit_unseen_province_or_city(refs):
    cities, _, _ = refs
    training = InspectionRecord(
        inspection_date=date(2026, 4, 1),
        adcode="230100",
        storage="chilled",
        sample_count=200,
        fail_count=1,
    )
    future = training.model_copy(
        update={"adcode": "140100", "inspection_date": date(2026, 5, 1), "fail_count": 190}
    )
    rate, province, city, provinces, posts = fit_empirical_bayes([training, future], cities)[
        "chilled"
    ]
    full = StorageCalibration(
        national_rate=rate,
        province_strength=province,
        city_strength=city,
        province_baselines=provinces,
        city_baselines=posts,
    )
    fold = _fit_weighted_eb([training], np.ones(1), full)
    assert lookup_baseline(future.adcode, fold).mean == pytest.approx(1.5 / 201)
    assert "14" not in fold.province_baselines and "140100" not in fold.city_baselines


def test_murphy_decomposition_exact_identity_and_beta_monotonicity():
    probs = np.array([0.05, 0.15, 0.35, 0.65, 0.85])
    samples = np.array([100.0, 80.0, 60.0, 40.0, 20.0])
    fails = np.array([3.0, 14.0, 20.0, 28.0, 18.0])
    metrics = evaluate_predictions(probs, samples, fails, n_bins=5)
    bin_ids = np.minimum(4, np.floor(probs * 5).astype(int))
    binned_brier = 0.0
    total_n = float(samples.sum())
    for b in range(5):
        m = bin_ids == b
        bn = float(samples[m].sum())
        if bn <= 0:
            continue
        p_bar = float((samples[m] * probs[m]).sum() / bn)
        binned_brier += (
            float(fails[m].sum()) * (p_bar - 1.0) ** 2
            + float((samples[m] - fails[m]).sum()) * p_bar**2
        ) / total_n
    assert binned_brier == pytest.approx(
        metrics.reliability - metrics.resolution + metrics.uncertainty, abs=1e-12
    )
    assert metrics.roc_auc == pytest.approx(15365.5 / 18011.0, abs=1e-12)
    assert metrics.top_10pct_lift is not None and metrics.top_10pct_lift > 1.5

    params = fit_beta_calibration(probs, samples, fails)
    assert params.a >= 0.0 and params.b >= 0.0
    grid = np.linspace(0.01, 0.99, 50)
    mapped = beta_calibrate(grid, params)
    assert np.all(np.diff(mapped) >= -1e-12)
    identity = beta_calibrate(grid, BetaCalibratorParams())
    np.testing.assert_allclose(identity, grid, atol=1e-6)


def test_empirical_bayes_shrinks_small_samples_more_than_large_samples(refs):
    cities = refs[0]
    d = date(2026, 6, 1)
    inspections = [
        InspectionRecord(
            inspection_date=d,
            adcode="230100",
            storage="frozen",
            sample_count=2000,
            fail_count=100,
        ),
        InspectionRecord(
            inspection_date=d,
            adcode="230200",
            storage="frozen",
            sample_count=5,
            fail_count=2,
        ),
        InspectionRecord(
            inspection_date=d,
            adcode="110000",
            storage="frozen",
            sample_count=1000,
            fail_count=10,
        ),
        InspectionRecord(
            inspection_date=d,
            adcode="310000",
            storage="frozen",
            sample_count=1000,
            fail_count=15,
        ),
    ]
    p_nat, _, _, prov_posts, city_posts = fit_empirical_bayes(inspections, cities)["frozen"]
    big_post = city_posts["230100"].mean
    small_post = city_posts["230200"].mean
    prov_mean = prov_posts["23"].mean
    assert abs(big_post - 0.05) < abs(small_post - 0.40)
    assert min(prov_mean, 0.40) <= small_post <= max(prov_mean, 0.40)
    assert 0.0 < p_nat < 0.2


def test_logistics_calibration_and_end_to_end_cli(tmp_path, refs, monkeypatch):
    cities, edges, params = refs
    rng = np.random.default_rng(7)
    start = date(2026, 1, 1)
    hubs = ["230100", "410100", "370100", "110000"]

    base_net = Network(cities, edges, params)
    true_mat = _prior_flow_matrix(
        "frozen", cities, edges, params, {"23": 1.5, "41": 1.4}, 0.75, 1.35, base_net
    )
    flows: list[LogisticsFlowRecord] = []
    obs_by_origin: dict[int, list[tuple[int, float]]] = {}
    for e in edges:
        if e.source in hubs:
            i, j = base_net.index[e.source], base_net.index[e.target]
            vol = float(true_mat[i, j] * 50_000.0)
            if vol >= 5.0:
                flows.append(
                    LogisticsFlowRecord(
                        origin_adcode=e.source,
                        target_adcode=e.target,
                        storage="frozen",
                        volume_tons=round(vol, 2),
                        mean_transit_days=e.days,
                    )
                )
                obs_by_origin.setdefault(i, []).append((j, vol))

    hyper, _, out_over = calibrate_logistics(flows, cities, edges, params)
    mix, r_scale, _ = hyper["frozen"]
    kl_before = _weighted_kl(
        _prior_flow_matrix("frozen", cities, edges, params, {}, 0.0, 1.0, base_net),
        obs_by_origin,
    )
    kl_after = _weighted_kl(
        _prior_flow_matrix(
            "frozen",
            cities,
            edges,
            params,
            out_over.get("frozen", {}),
            mix,
            r_scale,
            base_net,
        ),
        obs_by_origin,
    )
    assert kl_after < kl_before

    events: list[ActiveEvent] = []
    for i in range(12):
        origin = hubs[i % len(hubs)]
        inc = start + timedelta(days=i * 12)
        rep = Report(
            title_concise=f"校准测试事件{i}",
            incident_date=inc,
            exposure_or_seizure_date=inc + timedelta(days=3),
            is_seized_or_recalled=True,
            foods=[Food(name="冻猪肉", mention="冻猪肉", storage="frozen")],
            hazard_type="pathogen",
            hazard_severity=5,
            supply_chain_level="L3",
            origin_location=cities[origin].location(),
            explicit_destinations=[],
            involved_volume_kg=50_000.0,
            volume_tier="large_10t_to_100t",
            plain_summary_for_elderly="测试事件。",
            confidence=0.9,
            media_sources=[
                Source(media="央视新闻", url=f"https://example.org/cal/{i}", published_at=inc)
            ],
        )
        events.append(activate(rep))

    inspections: list[InspectionRecord] = []
    for w in range(24):
        day = start + timedelta(days=w * 7 + 3)
        for code in hubs + ["440100", "510100"]:
            elevated = any(
                e.origin_location.adcode == code and 1 <= (day - e.incident_date).days <= 14
                for e in events
            )
            p = 0.25 if elevated else 0.015
            inspections.append(
                InspectionRecord(
                    inspection_date=day,
                    adcode=code,
                    storage="frozen",
                    sample_count=40,
                    fail_count=int(rng.binomial(40, p)),
                )
            )

    metrics = rolling_origin_evaluate(events, inspections, cities, edges, params, flows, folds=3)
    cal = metrics["calibrated_model"]
    phys = metrics["uncalibrated_physics"]
    assert cal.brier_skill_score > 0.0
    assert cal.log_loss < phys.log_loss
    assert cal.ece < phys.ece

    ev_path = tmp_path / "events.json"
    in_path = tmp_path / "inspections.jsonl"
    fl_path = tmp_path / "flows.json"
    art_path = tmp_path / "calibration.json"
    ev_path.write_bytes(TypeAdapter(list[ActiveEvent]).dump_json(events))
    in_path.write_text("\n".join(r.model_dump_json() for r in inspections), encoding="utf-8")
    fl_path.write_bytes(TypeAdapter(list[LogisticsFlowRecord]).dump_json(flows))

    from safebasket.cli import backtest_cmd, calibrate_cmd

    bt_out = json.loads(
        backtest_cmd(
            parser().parse_args(
                [
                    "backtest",
                    "--events",
                    str(ev_path),
                    "--inspections",
                    str(in_path),
                    "--folds",
                    "3",
                ]
            )
        )
    )
    assert "calibrated_model" in bt_out
    calibrate_cmd(
        parser().parse_args(
            [
                "calibrate",
                "--events",
                str(ev_path),
                "--inspections",
                str(in_path),
                "--logistics",
                str(fl_path),
                "--out",
                str(art_path),
                "--folds",
                "3",
            ]
        )
    )
    assert art_path.exists()
    direct_cal = fit_calibration(events, inspections, cities, edges, params, flows)
    assert direct_cal.storages["frozen"].event_hazard_scale > 0

    out_dir = tmp_path / "out"
    state_dir = tmp_path / "state"
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    meta: MetaPayload = run(
        parser().parse_args(
            [
                "run",
                "--simulation",
                "--calibration",
                str(art_path),
                "--state-dir",
                str(state_dir),
                "--out-dir",
                str(out_dir),
            ]
        ),
        start,
    )
    assert meta.calibration_status == "calibrated"
    harbin = CityRiskPayload.model_validate_json((out_dir / "cities/230100.json").read_bytes())
    sf = harbin.series["冻猪肉"]
    assert sf.calibrated_fail_prob is not None and sf.fail_prob_ci90 is not None
    assert sf.fail_prob_ci90[0] <= sf.fail_prob_ci90[1]
    assert sf.risk_ratio is not None and sf.risk_ratio > 1.0


def test_em_deconvolves_hub_baseline_under_outbreak_contamination(refs):
    cities, edges, params = refs
    rng = np.random.default_rng(19)
    start = date(2026, 1, 1)
    hubs = ["230100", "410100", "370100"]
    events = [
        activate(
            Report(
                title_concise=f"去混叠事件{i}",
                incident_date=start + timedelta(days=i * 14),
                exposure_or_seizure_date=start + timedelta(days=i * 14 + 3),
                is_seized_or_recalled=True,
                foods=[Food(name="冻猪肉", mention="冻猪肉", storage="frozen")],
                hazard_type="pathogen",
                hazard_severity=5,
                supply_chain_level="L3",
                origin_location=cities[hubs[i % len(hubs)]].location(),
                explicit_destinations=[],
                involved_volume_kg=60_000.0,
                volume_tier="large_10t_to_100t",
                plain_summary_for_elderly="测试事件。",
                confidence=0.95,
                media_sources=[
                    Source(
                        media="央视新闻",
                        url=f"https://example.org/em/{i}",
                        published_at=start + timedelta(days=i * 14),
                    )
                ],
            )
        )
        for i in range(18)
    ]
    net = Network(cities, edges, params)
    spreads = {e.event_id: net.spread_with_variance(e, "frozen") for e in events}
    inspections: list[InspectionRecord] = []
    sample_cities = [*hubs, "140300", "211000", "330200"]
    for week in range(36):
        day = start + timedelta(days=week * 7 + 3)
        for code in sample_cities:
            h_ev = 0.0
            for ev in events:
                if ev.incident_date >= day:
                    continue
                hit = spreads[ev.event_id].get(code)
                if hit is None:
                    continue
                val = impulse(
                    ev,
                    "frozen",
                    [hit.propagation],
                    params,
                    day,
                    transit_variances=[hit.transit_variance],
                )[0, 14]
                h_ev += -np.log1p(-float(val))
            p = float(np.clip(-np.expm1(-(-np.log1p(-0.015) + 0.65 * h_ev)), 1e-4, 0.95))
            inspections.append(
                InspectionRecord(
                    inspection_date=day,
                    adcode=code,
                    storage="frozen",
                    sample_count=60,
                    fail_count=int(rng.binomial(60, p)),
                )
            )
    raw_eb = fit_empirical_bayes(inspections, cities)["frozen"][4]
    cal = fit_calibration(events, inspections, cities, edges, params).storages["frozen"]
    for hub in hubs:
        raw_err = abs(raw_eb[hub].mean - 0.015)
        em_err = abs(cal.city_baselines[hub].mean - 0.015)
        assert em_err < raw_err * 0.25
        assert cal.city_baselines[hub].mean < 0.045


def test_estimate_outbound_avoids_population_and_unobserved_bias(refs):
    cities, edges, params = refs
    origins = ["230100", "410100", "440100", "110000"]
    true_mult = {"23": 1.5, "41": 1.0, "44": 1.0, "11": 1.0}
    net = Network(cities, edges, params)
    mat = _prior_flow_matrix("frozen", cities, edges, params, true_mult, 0.0, 1.0, net)
    obs_pairs = {
        (e.source, e.target): float(mat[net.index[e.source], net.index[e.target]] * 100_000.0)
        for e in edges
        if e.source in origins
    }
    est = _estimate_outbound(obs_pairs, cities, params, edges, "frozen")
    assert est["23"] > est["44"] and est["23"] > est["11"]
    for neutral in ("41", "44", "11"):
        assert 0.80 <= est[neutral] <= 1.05


def test_media_coverage_calibration_improves_oos_predictions(refs):
    cities, edges, params = refs
    rng = np.random.default_rng(77)
    hubs = ["230100", "410100", "370100", "110000"]
    start = date(2026, 1, 1)
    events: list[ActiveEvent] = []
    neutral: list[ActiveEvent] = []
    for idx in range(20):
        origin = hubs[idx % len(hubs)]
        inc = start + timedelta(days=idx * 10)
        sources = (
            [
                Source(
                    media=m,
                    url=f"https://example.org/mc/{idx}/{k}",
                    published_at=inc + timedelta(days=min(k, 2)),
                )
                for k, m in enumerate(("央视新闻", "新华社", "人民日报", "第一财经", "财新"))
            ]
            if idx % 2 == 0
            else [Source(media="自媒体A", url=f"https://example.org/mc/{idx}/0", published_at=inc)]
        )
        rep = Report(
            title_concise=f"媒体校准测试{idx}",
            incident_date=inc,
            exposure_or_seizure_date=inc + timedelta(days=3),
            is_seized_or_recalled=True,
            foods=[Food(name="冻猪肉", mention="冻猪肉", storage="frozen")],
            hazard_type="pathogen",
            hazard_severity=4,
            supply_chain_level="L3",
            origin_location=cities[origin].location(),
            explicit_destinations=[],
            involved_volume_kg=None,
            volume_tier="medium_100kg_to_10t",
            plain_summary_for_elderly="测试。",
            confidence=0.9,
            media_sources=sources,
        )
        events.append(activate(rep))
        neutral.append(
            activate(
                rep.model_copy(
                    update={
                        "media_sources": [
                            Source(
                                media="普通媒体",
                                url=f"https://example.org/mcn/{idx}",
                                published_at=inc,
                            )
                        ]
                    }
                )
            )
        )
    net = Network(cities, edges, params)
    spreads = {e.event_id: net.spread_with_variance(e, "frozen") for e in events}
    inspections: list[InspectionRecord] = []
    for w in range(30):
        day = start + timedelta(days=w * 7 + 3)
        for code in [*hubs, "440100", "510100"]:
            h_ev = 0.0
            for ev in events:
                if ev.incident_date >= day:
                    continue
                hit = spreads[ev.event_id].get(code)
                if hit is None:
                    continue
                val = impulse(
                    ev,
                    "frozen",
                    [hit.propagation],
                    params,
                    day,
                    transit_variances=[hit.transit_variance],
                    media_elasticity=0.85,
                )[0, 14]
                h_ev += -np.log1p(-float(val))
            p = float(np.clip(-np.expm1(-(-np.log1p(-0.015) + 0.55 * h_ev)), 1e-4, 0.95))
            inspections.append(
                InspectionRecord(
                    inspection_date=day,
                    adcode=code,
                    storage="frozen",
                    sample_count=50,
                    fail_count=int(rng.binomial(50, p)),
                )
            )
    m_with = rolling_origin_evaluate(events, inspections, cities, edges, params, folds=3)[
        "calibrated_model"
    ]
    m_no = rolling_origin_evaluate(neutral, inspections, cities, edges, params, folds=3)[
        "calibrated_model"
    ]
    assert m_with.log_loss < m_no.log_loss
    assert (m_with.pr_auc or 0.0) > (m_no.pr_auc or 0.0)


def test_secondary_redistribution_toggle_suppresses_l2_spill(refs, report):
    cities, edges, params = refs
    report.supply_chain_level = "L3"
    report.origin_location = cities["230100"].location()
    report.explicit_destinations = [cities["371300"].location()]
    report.foods = [Food(name="冻猪肉", mention="冻猪肉", storage="frozen")]
    event = activate(report)

    with_sec = Network(cities, edges, params).spread(event, "frozen")
    no_sec_params = params.model_copy(update={"secondary_redistribution": False})
    without_sec = Network(cities, edges, no_sec_params).spread(event, "frozen")
    assert set(without_sec) <= set(with_sec)
    assert len(with_sec) > len(without_sec) or any(
        with_sec[c].transfer_weight > without_sec[c].transfer_weight
        for c in without_sec
        if c not in ("230100", "371300")
    )


def test_lift_splits_tied_risk_by_batch_count():
    metrics = evaluate_predictions(
        np.array([0.2, 0.2, 0.01]), np.array([5.0, 15.0, 80.0]), np.array([0.0, 4.0, 1.0])
    )
    assert metrics.top_10pct_lift == pytest.approx(4.0)


def test_ml_weights_batches_and_ignores_test_counts(refs, monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from benchmark_risk_model import _predict_ml

    cities, _, _ = refs
    record = InspectionRecord(
        inspection_date=date(2026, 3, 4),
        adcode=next(iter(cities)),
        storage="ambient",
        sample_count=10,
        fail_count=2,
    )
    train = [record, record.model_copy(update={"sample_count": 90, "fail_count": 0})]
    test = [r.model_copy(update={"inspection_date": date(2026, 4, 1)}) for r in train]
    hazard = np.array([0.0, 0.8])
    predictions = _predict_ml(train, test, cities, np.zeros(2), hazard)
    for p in predictions.values():
        np.testing.assert_allclose(p, [0.02, 0.02], atol=1e-6)
    with pytest.raises(ValueError, match="precede"):
        _predict_ml(test, train, cities, hazard, hazard)

    repeated = train * 60
    train_hazards = np.tile(hazard[::-1], len(repeated) // 2)
    fitted = _predict_ml(repeated, test, cities, train_hazards, hazard)
    for plain, hybrid in (
        ("gradient_boosting", "physics_gbdt"),
        ("lightgbm", "physics_lightgbm"),
        ("catboost", "physics_catboost"),
    ):
        assert fitted[plain][0] == fitted[plain][1]
        assert fitted[hybrid][0] < fitted[hybrid][1]
    screened = _predict_ml(repeated, test, cities, train_hazards, hazard, screening_only=True)
    np.testing.assert_array_equal(screened["physics_gbdt"], fitted["physics_gbdt"])


def test_catboost_category_statistics_use_batch_counts_and_handle_new_cities(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from benchmark_risk_model import _catboost

    cities = np.array([["甲"], ["乙"], ["丙"]], dtype=object)
    predictions = _catboost(
        np.vstack([cities, cities]),
        np.vstack([cities, [["丁"]]]),
        np.repeat([0.0, 1.0], 3),
        np.array([990, 900, 600, 10, 100, 400], dtype=float),
        categorical_count=1,
    )
    assert 0 < predictions[0] < predictions[1] < predictions[2] < 1
    assert 0 < predictions[3] < 1


def test_real_inspection_dataset_integrity_and_benchmark(refs):
    import sys
    from pathlib import Path

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from benchmark_risk_model import _legacy_parameters, _record_hazards, load_real_dataset

    from safebasket.cli import ROOT

    cities, edges, current_params = refs
    dataset_dir = ROOT / "data_ref/real_inspections"
    events, inspections, logistics, manifest = load_real_dataset(dataset_dir)

    assert manifest["synthetic"] is False
    assert manifest["source_overlap_count"] == 0
    assert manifest["target_notice_count"] >= 30
    assert sum(r.sample_count for r in inspections) >= 20_000
    assert len({r.adcode for r in inspections}) >= 30
    assert len(logistics) > 0
    assert all(r.adcode in cities for r in inspections)
    assert all(e.origin_location.adcode in cities for e in events)

    legacy_params = _legacy_parameters(current_params)
    assert legacy_params.secondary_redistribution is False
    assert legacy_params.pre_exposure_gain == 0.0
    assert legacy_params.diffusion_exponent == 1.0

    sample_recs = inspections[-60:]
    h_leg = _record_hazards(sample_recs, events, cities, edges, legacy_params)
    h_cur = _record_hazards(sample_recs, events, cities, edges, current_params)
    assert int(((h_leg > 0.0) | (h_cur > 0.0)).sum()) > 0
    assert np.all(np.isfinite(h_leg)) and np.all(np.isfinite(h_cur))


def test_null_signal_shrinks_event_hazard_to_zero_and_guards_partial_year_seasonality(refs):
    cities, edges, params = refs
    start = date(2026, 3, 1)
    events = [
        activate(
            Report(
                title_concise=f"无关事件{i}",
                incident_date=start + timedelta(days=i * 15),
                exposure_or_seizure_date=start + timedelta(days=i * 15 + 2),
                is_seized_or_recalled=True,
                foods=[Food(name="冻猪肉", mention="冻猪肉", storage="frozen")],
                hazard_type="pathogen",
                hazard_severity=4,
                supply_chain_level="L3",
                origin_location=cities["230100" if i % 2 == 0 else "410100"].location(),
                explicit_destinations=[],
                involved_volume_kg=40_000.0,
                volume_tier="large_10t_to_100t",
                plain_summary_for_elderly="测试。",
                confidence=0.9,
                media_sources=[
                    Source(
                        media="央视新闻",
                        url=f"https://example.org/null/{i}",
                        published_at=start + timedelta(days=i * 15),
                    )
                ],
            )
        )
        for i in range(10)
    ]
    inspections: list[InspectionRecord] = []
    for week in range(20):
        day = start + timedelta(days=week * 7)
        for code, n_samp, fails in (("230100", 200, 1), ("410100", 200, 4), ("500000", 200, 1)):
            inspections.append(
                InspectionRecord(
                    inspection_date=day,
                    adcode=code,
                    storage="frozen",
                    sample_count=n_samp,
                    fail_count=fails,
                )
            )
    cal = fit_calibration(events, inspections, cities, edges, params).storages["frozen"]
    assert cal.event_hazard_scale < 1e-4
    assert cal.seasonal.sin1 == 0.0 and cal.seasonal.cos1 == 0.0


def test_real_od_powerlaw_gravity_beats_legacy_multihop_kl(refs):
    import sys
    from collections import defaultdict
    from pathlib import Path

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from benchmark_risk_model import _legacy_parameters, load_real_dataset

    from safebasket.cli import ROOT
    from safebasket.model.calibration import _outbound_reach_matrix

    cities, edges, current_params = refs
    legacy_params = _legacy_parameters(current_params)
    _, _, logistics, _ = load_real_dataset(ROOT / "data_ref/real_inspections")

    cur_net = Network(cities, edges, current_params)
    leg_net = Network(cities, edges, legacy_params)
    tot_vol = 0.0
    cur_num = 0.0
    leg_num = 0.0
    for storage in ("chilled", "frozen", "perishable", "durable", "live", "ambient"):
        obs_by_origin: dict[int, list[tuple[int, float]]] = defaultdict(list)
        s_vol = 0.0
        for rec in logistics:
            if (
                rec.storage == storage
                and rec.origin_adcode in cities
                and rec.target_adcode in cities
            ):
                obs_by_origin[cur_net.index[rec.origin_adcode]].append(
                    (cur_net.index[rec.target_adcode], rec.volume_tons)
                )
                s_vol += rec.volume_tons
        if s_vol <= 0.0:
            continue
        cur_mat = _prior_flow_matrix(
            storage,
            cities,
            edges,
            current_params,
            {},
            current_params.flow_radiation_mix,
            1.0,
            cur_net,
        )
        leg_mat = _prior_flow_matrix(
            storage,
            cities,
            edges,
            legacy_params,
            {},
            legacy_params.flow_radiation_mix,
            1.0,
            leg_net,
        )
        cur_num += s_vol * _weighted_kl(_outbound_reach_matrix(cur_mat, cur_net.eta), obs_by_origin)
        leg_num += s_vol * _weighted_kl(_outbound_reach_matrix(leg_mat, leg_net.eta), obs_by_origin)
        tot_vol += s_vol

    assert tot_vol > 0.0
    assert (cur_num / tot_vol) < (leg_num / tot_vol) - 0.2
