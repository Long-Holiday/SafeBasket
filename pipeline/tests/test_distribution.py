from datetime import timedelta

import numpy as np
import pytest

from safebasket.contracts.calibration import InspectionRecord
from safebasket.contracts.event import (
    DistributionPlan,
    ProcessingStage,
    ReleaseWindow,
    Report,
    Source,
)
from safebasket.contracts.output import TODAY
from safebasket.model.calibration import _prepare_terms, _raw_hazards_for_records, as_of_events
from safebasket.model.distribution import release_flows
from safebasket.model.impulse_curve import impulse
from safebasket.model.risk_fusion import Forecast
from safebasket.state.deduplicator import activate


@pytest.fixture
def chain(report, refs):
    cities, _, _ = refs
    source = report.media_sources[0]
    start = source.published_at - timedelta(days=19)
    window = ReleaseWindow(first=start, last=start + timedelta(days=7))
    stages = []
    for code, output, storage, offset, fraction, level, dest in [
        ("140100", "冻分割肉", "frozen", 9, 0.6, "L3", [cities["220100"].location()]),
        ("220100", "猪肉罐头", "ambient", 13, 0.5, "L1", []),
    ]:
        day = start + timedelta(days=offset)
        stages.append(
            ProcessingStage(
                location=cities[code].location(),
                output={"name": output, "mention": output, "storage": storage},
                release=ReleaseWindow(first=day, last=day),
                fraction=fraction,
                level=level,
                destinations=dest,
            )
        )
    plan = DistributionPlan(source_url=source.url, release=window, stages=stages)
    earlier = Source(media="日报", url="https://example.org/first", published_at=start)
    return Report.model_validate(
        {
            **report.model_dump(),
            "incident_date": start,
            "foods": [report.foods[1]],
            "media_sources": [earlier, source],
            "distribution_plan": plan,
        }
    )


def test_documented_chain_is_causal_and_conserves_shares(chain, refs):
    active = activate(chain)
    day = chain.media_sources[-1].published_at
    (earlier,) = as_of_events([active], day - timedelta(days=1))
    assert earlier.distribution_plan is None
    assert [f.event.food_names for f in release_flows(active, day - timedelta(days=1))] == [
        ["鲜猪肉"]
    ]
    duplicate = chain.model_copy(update={"distribution_plan": None})
    merged = activate(duplicate, active)
    flows = list(release_flows(merged, day))
    np.testing.assert_allclose([f.fraction for f in flows], [0.4, 0.3, 0.3])
    assert [f.event.origin_location.adcode for f in flows] == ["230100", "140100", "220100"]
    forecast = Forecast(*refs, day)
    outputs = {c.adcode: (series, traces) for c, series, traces in forecast.compute([merged])}
    assert "猪肉罐头" not in outputs["140100"][0]
    series, traces = outputs["220100"]
    assert "第2次加工" in series["猪肉罐头"].point_explanations[TODAY][0].reason
    assert traces[active.event_id].origin_adcode == "230100"
    routes = traces[active.event_id].propagation_by_food
    thawed, canned = routes["冻分割肉"], routes["猪肉罐头"]
    assert (thawed.relation, thawed.processing_stage) == ("explicit_destination", 1)
    assert (canned.relation, canned.processing_stage) == ("local", 2)
    assert canned.release == chain.distribution_plan.stages[1].release
    assert traces[active.event_id].is_seized and canned.control_date is None


def test_daily_cohorts_equal_single_release_average_and_match_calibration(chain, refs):
    event = activate(chain)
    plan = event.distribution_plan
    day = chain.media_sources[-1].published_at
    forecast = Forecast(*refs, day)
    route = forecast.network.spread(event, "chilled")["230100"]
    sustained = impulse(event, "chilled", [route], refs[2], day)
    pulses = []
    for i in range(plan.release.days):
        d = plan.release.first + timedelta(days=i)
        single = plan.model_copy(update={"release": ReleaseWindow(first=d, last=d)})
        pulses.append(
            impulse(
                event.model_copy(update={"distribution_plan": single}),
                "chilled",
                [route],
                refs[2],
                day,
            )
        )
    np.testing.assert_allclose(sustained, np.mean(pulses, axis=0), atol=1e-12)
    for code, storage, impact in forecast.impacts(event):
        if impact.propagation.relation == "inferred":
            continue
        first = impact.flow.event.release_start
        assert not impact.values[: max(0, TODAY + (first - day).days + 1)].any()
        record = InspectionRecord(
            inspection_date=day, adcode=code, storage=storage, sample_count=1, fail_count=0
        )
        terms = _prepare_terms([record], storage, [event], forecast.network, refs[2])
        hazard = _raw_hazards_for_records(terms, 1.0, 1.0, refs[2].media_coverage.prior_elasticity)
        assert -np.expm1(-hazard[0]) == pytest.approx(impact.values[TODAY])


def test_reject_unsupported_processing_and_overlapping_releases(chain, refs):
    data = chain.model_dump()
    plan = data["distribution_plan"]
    plan["source_url"] = "https://example.org/unlisted"
    with pytest.raises(ValueError, match="dated evidence"):
        Report.model_validate(data)
    plan["source_url"] = chain.media_sources[-1].url
    second = plan["stages"][1]
    second["location"] = refs[0]["110000"].location()
    with pytest.raises(ValueError, match="upstream"):
        Report.model_validate(data)
    second["location"] = refs[0]["220100"].location()
    second["release"] = plan["release"]
    with pytest.raises(ValueError, match="upstream"):
        Report.model_validate(data)
