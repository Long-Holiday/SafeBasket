import re
from datetime import timedelta

import pytest
from pydantic import ValidationError

from safebasket.cli import parser
from safebasket.contracts.event import Food
from safebasket.contracts.output import (
    CityRiskPayload,
    EventsPayload,
    MetaPayload,
    SummaryPayload,
    TimelinePayload,
)
from safebasket.contracts.reference import NATION
from safebasket.contracts.tip import HealthTip, TipPayload
from safebasket.pipeline import run
from safebasket.reference import ROOT
from safebasket.state.deduplicator import activate
from safebasket.state.repository import FileStore, Snapshot


@pytest.fixture
def tip():
    sample = ROOT / "pipeline/src/safebasket/health_tip.json"
    return HealthTip.model_validate_json(sample.read_bytes())


def test_full_run_offline_replay_and_corrupt_snapshot(tmp_path, now, report, monkeypatch):
    out = tmp_path / "output"
    state = tmp_path / "state"
    args = parser().parse_args(["run", "--state-dir", str(state), "--out-dir", str(out)])
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    state.mkdir()
    snapshot = Snapshot(events=[activate(report)], seen={"a" * 64: now.date() - timedelta(days=1)})
    FileStore(state).save(snapshot)
    meta = run(args, now)
    assert meta.pipeline_status == "degraded_llm" and meta.active_event_count == 1
    assert not FileStore(state).load().seen
    summary = SummaryPayload.model_validate_json((out / "summary.json").read_bytes())
    assert {p.stem for p in (out / "cities").iterdir()} == summary.cities.keys()
    path = out / "cities/140100.json"
    city = CityRiskPayload.model_validate_json(path.read_bytes())
    assert city.data_version == summary.data_version == meta.data_version
    frozen = city.series["冻猪肉"]
    top = max(series.scores[14] for series in city.series.values())
    assert summary.cities["140100"].today_max_score == top >= frozen.scores[14] > 0
    (point,) = frozen.point_explanations[14]
    assert city.events[point.event_id].propagation.relation == "explicit_destination"
    timeline = TimelinePayload.model_validate_json((out / "timeline.json").read_bytes())
    assert timeline.scores["冻猪肉"]["140100"] == frozen.scores
    assert timeline.scores.keys() == {"冻猪肉", "鲜猪肉"}
    quiet = [c for c in summary.cities if not any(c in by for by in timeline.scores.values())]
    untouched = CityRiskPayload.model_validate_json((out / f"cities/{quiet[0]}.json").read_bytes())
    assert not untouched.series and summary.cities[quiet[0]].top_food is None
    (digest,) = EventsPayload.model_validate_json((out / "events.json").read_bytes()).events
    reach = {item.adcode: item for item in digest.reach}
    assert digest.event_id == point.event_id and reach["230100"].relation == "local"
    assert reach["140100"].peak_score >= point.contribution_score
    original = path.read_bytes()
    args.skip_llm = True
    run(args, now)
    assert path.read_bytes() == original
    run(args, now + timedelta(days=1))
    next_city = CityRiskPayload.model_validate_json(path.read_bytes())
    assert next_city.series["冻猪肉"].scores[:-1] == frozen.scores[1:]
    version = (out / "meta.json").read_bytes()
    (state / "events_active.json").write_text("[")
    with pytest.raises(ValidationError):
        run(args, now + timedelta(days=2))
    assert (out / "meta.json").read_bytes() == version


def test_complete_outage_keeps_last_success_and_catches_up(tmp_path, now, report, tip, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    data = Snapshot(events=[activate(report)])
    data.meta.last_success = now - timedelta(hours=13)
    FileStore(state).save(data)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")

    def fail(google, bing, queries, backup, spans, hours, raw_dir):
        assert hours == 48
        return [], len(queries)

    monkeypatch.setattr("safebasket.pipeline.collect", fail)
    monkeypatch.setattr("safebasket.pipeline.discover", lambda *_: tip)
    args = parser().parse_args(
        ["run", "--state-dir", str(state), "--out-dir", str(tmp_path / "data")]
    )
    meta = run(args, now)
    result = FileStore(state).load()
    assert meta.pipeline_status == "degraded_ingest" and meta.active_event_count == 1
    assert meta.degraded_notice is None
    city = CityRiskPayload.model_validate_json(
        next((tmp_path / "data/cities").iterdir()).read_bytes()
    )
    assert "模型" in city.daily_advice.headline or "已收录报道" in city.daily_advice.headline
    assert result.meta.last_success == data.meta.last_success and result.meta.failures == 1
    (archive,) = (tmp_path / ".recordings/runs").iterdir()
    replayed = parser().parse_args(
        ["run", "--replay", str(archive), "--state-dir", str(tmp_path / "replay/state")]
        + ["--out-dir", str(tmp_path / "replay/data")]
    )
    assert run(replayed, now + timedelta(days=30)) == meta
    monkeypatch.setattr("safebasket.pipeline.discover", lambda *_: None)
    later = run(args, now + timedelta(minutes=1))
    published = TipPayload.model_validate_json((tmp_path / "data/health_tip.json").read_bytes())
    assert (published.tip, published.data_version) == (tip, later.data_version)


@pytest.mark.parametrize(
    ("status", "hours", "expected"),
    [
        ("healthy", 23, "healthy"),
        ("healthy", 25, "degraded_llm"),
        ("degraded_ingest", 1, "degraded_ingest"),
    ],
)
def test_offline_recompute_carries_status_until_news_is_stale(
    tmp_path, now, report, status, hours, expected
):
    state = tmp_path / "state"
    state.mkdir()
    data = Snapshot(events=[activate(report)])
    data.meta.status = status
    data.meta.last_success = now - timedelta(hours=hours)
    FileStore(state).save(data)
    args = parser().parse_args(
        ["run", "--skip-llm", "--state-dir", str(state), "--out-dir", str(tmp_path / "data")]
    )
    meta = run(args, now)
    assert meta.pipeline_status == expected
    assert (meta.degraded_notice is None) == (expected != "degraded_llm")
    saved = FileStore(state).load().meta
    assert (saved.status, saved.last_success, saved.failures) == (
        status,
        data.meta.last_success,
        0,
    )


def test_simulation_never_reads_or_writes_real_state(tmp_path, now):
    state = tmp_path / "state"
    out = tmp_path / "data"
    args = parser().parse_args(
        ["run", "--simulation", "--dry-run", "--state-dir", str(state), "--out-dir", str(out)]
    )
    meta = run(args, now - timedelta(days=365))
    assert meta.pipeline_status == "simulation" and meta.active_event_count == 1
    assert not out.exists() and not state.exists()


@pytest.mark.parametrize(
    "payload",
    [CityRiskPayload, EventsPayload, MetaPayload, SummaryPayload, TimelinePayload, TipPayload],
)
def test_published_fields_never_claim_food_is_safe(payload):
    schema = payload.model_json_schema()
    fields = {
        name
        for model in (schema, *schema.get("$defs", {}).values())
        for name in model.get("properties", {})
    }
    assert fields
    assert not {name for name in fields if re.search(r"safe|harmless|risk_?free", name)}


def test_nationwide_export_return_reaches_all_cities_and_respects_containment(
    tmp_path, now, report, refs
):
    out = tmp_path / "out"
    state = tmp_path / "state"
    state.mkdir()
    export_report = report.model_copy(
        update={
            "title_concise": "中国出口德国瓷器餐具铅超标被退回",
            "foods": [Food(name="瓷器餐具", mention="瓷器餐具", storage="ambient")],
            "origin_location": NATION,
            "supply_chain_level": "L4",
            "explicit_destinations": [refs[0]["140100"].location()],
            "is_seized_or_recalled": False,
            "exposure_or_seizure_date": None,
            "involved_volume_kg": None,
            "plain_summary_for_elderly": "中国出口德国的瓷器餐具铅超标被退回。",
        }
    )
    FileStore(state).save(Snapshot(events=[activate(export_report)]))
    args = parser().parse_args(
        ["run", "--skip-llm", "--state-dir", str(state), "--out-dir", str(out)]
    )
    run(args, now)
    (digest,) = EventsPayload.model_validate_json((out / "events.json").read_bytes()).events
    assert (digest.origin_adcode, digest.origin_city) == ("100000", "全国")
    assert len(digest.reach) == 340
    by_code = {item.adcode: item for item in digest.reach}
    assert by_code["140100"].relation == "explicit_destination"
    assert by_code["110000"].relation == "inferred"
    assert by_code["140100"].peak_score >= by_code["110000"].peak_score
    city = CityRiskPayload.model_validate_json((out / "cities/110000.json").read_bytes())
    assert "瓷器餐具" in city.series
    (point,) = city.series["瓷器餐具"].point_explanations[14]
    assert "全国影响，非确认本地流向" in point.reason

    contained = export_report.model_copy(
        update={
            "explicit_destinations": [],
            "is_seized_or_recalled": True,
            "exposure_or_seizure_date": now.date(),
            "confirmed_no_distribution": True,
        }
    )
    FileStore(state).save(Snapshot(events=[activate(contained)]))
    run(args, now)
    (contained_digest,) = EventsPayload.model_validate_json(
        (out / "events.json").read_bytes()
    ).events
    assert contained_digest.is_contained and contained_digest.reach == []


def test_queries_option_filters_groups_and_rejects_unknown(tmp_path, now, monkeypatch):
    state = tmp_path / "state"
    out = tmp_path / "data"
    state.mkdir()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    seen = []

    def fake_collect(google, bing, queries, backup, spans, hours, raw_dir):
        seen.append(list(queries))
        return [], 0

    monkeypatch.setattr("safebasket.pipeline.collect", fake_collect)
    monkeypatch.setattr("safebasket.pipeline.discover", lambda *_: None)
    args = parser().parse_args(
        [
            "run",
            "--queries",
            "export_return",
            "food_contact",
            "--state-dir",
            str(state),
            "--out-dir",
            str(out),
        ]
    )
    meta = run(args, now)
    assert seen == [["export_return", "food_contact"]] and meta.pipeline_status == "healthy"
    bad = parser().parse_args(
        ["run", "--queries", "nonexistent", "--state-dir", str(state), "--out-dir", str(out)]
    )
    with pytest.raises(ValueError, match="Unknown query groups"):
        run(bad, now)
