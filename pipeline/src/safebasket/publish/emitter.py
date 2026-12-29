from collections.abc import Iterable
from datetime import timedelta
from itertools import chain
from pathlib import Path

from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.output import (
    TODAY,
    Advice,
    Band,
    CityRiskPayload,
    CitySummary,
    EventBrief,
    EventDigest,
    EventsPayload,
    MetaPayload,
    Reach,
    Series,
    SummaryPayload,
    TimelinePayload,
    Trace,
    Version,
)
from safebasket.contracts.reference import FOODS, City, Food


def band(score: int) -> Band:
    return "high" if score >= 60 else "medium" if score >= 30 else "low"


def describe(
    city: City, series: dict[Food, Series], meta: MetaPayload
) -> tuple[CitySummary, Advice]:
    top = max(FOODS, key=lambda f: series[f].today_score)
    score = series[top].today_score
    peak = max(max(s.scores[TODAY : TODAY + 8]) for s in series.values())
    summary = CitySummary(
        name=city.short,
        province=city.province.removesuffix("省").removesuffix("市"),
        today_max_score=score,
        peak_7d_score=peak,
        top_category=top,
        level=band(score),
    )
    groups = {
        level: [f for f in FOODS if band(series[f].today_score) == level]
        for level in ("high", "medium", "low")
    }
    if meta.pipeline_status != "healthy":
        headline = meta.degraded_notice or "数据不完整，请查看当地监管通报。"
    elif score >= 30:
        headline = (
            f"{city.short}今日{series[top].label}模型指数{score}，请核对监管通报，避开涉事批次。"
        )
    else:
        headline = "已收录报道未显示明显风险信号，不代表食品绝对安全。请留意当地监管通报。"
    advice = Advice(
        overall_level=summary.level,
        headline=headline,
        avoid_categories=groups["high"],
        caution_categories=groups["medium"],
        safe_categories=groups["low"],
    )
    return summary, advice


def reach_of(code: str, series: dict[Food, Series], traces: dict[str, Trace]) -> dict[str, Reach]:
    reach: dict[str, Reach] = {}
    for food, curve in series.items():
        for point in chain.from_iterable(curve.point_explanations.values()):
            known = reach.get(point.event_id)
            if known is None or point.contribution_score > known.peak_score:
                route = traces[point.event_id].propagation_by_category[food]
                reach[point.event_id] = Reach(
                    adcode=code,
                    peak_score=point.contribution_score,
                    relation=route.relation,
                    estimated_transit_days=route.estimated_transit_days,
                )
    return reach


def write(path: Path, payload: Version) -> None:
    raw = payload.model_dump_json().encode()
    type(payload).model_validate_json(raw)
    path.write_bytes(raw)


def emit(
    out: Path,
    meta: MetaPayload,
    expected: set[str],
    events: list[ActiveEvent],
    results: Iterable[tuple[City, dict[Food, Series], dict[str, Trace]]],
) -> None:
    (out / "cities").mkdir()
    version = dict(Version(anchor_date=meta.anchor_date, data_version=meta.data_version))
    dates = [meta.anchor_date + timedelta(days=i) for i in range(-TODAY, TODAY + 1)]
    summaries: dict[str, CitySummary] = {}
    timeline: dict[Food, dict[str, list[int]]] = {food: {} for food in FOODS}
    reached: dict[str, list[Reach]] = {event.event_id: [] for event in events}
    for city, series, traces in results:
        code = city.adcode
        if code in summaries or code not in expected:
            raise ValueError(f"Duplicate or unexpected city: {code}")
        summaries[code], advice = describe(city, series, meta)
        for food, curve in series.items():
            if any(curve.scores):
                timeline[food][code] = curve.scores
        for event_id, item in reach_of(code, series, traces).items():
            reached[event_id].append(item)
        write(
            out / "cities" / f"{code}.json",
            CityRiskPayload(
                **version,
                adcode=code,
                city_name=city.city,
                province_name=city.province,
                dates=dates,
                daily_advice=advice,
                events=traces,
                series=series,
            ),
        )
    if expected != summaries.keys():
        raise ValueError("Missing city output")
    digests = [
        EventDigest(
            **dict(EventBrief.of(event)),
            event_id=event.event_id,
            food_categories=event.food_categories,
            is_contained=event.confirmed_no_distribution,
            reach=sorted(reached[event.event_id], key=lambda r: (-r.peak_score, r.adcode)),
        )
        for event in sorted(events, key=lambda e: (e.incident_date, e.event_id), reverse=True)
    ]
    write(out / "summary.json", SummaryPayload(**version, cities=summaries))
    write(out / "timeline.json", TimelinePayload(**version, dates=dates, scores=timeline))
    write(out / "events.json", EventsPayload(**version, events=digests))
    write(out / "meta.json", meta)
