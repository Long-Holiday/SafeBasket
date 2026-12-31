from collections import defaultdict
from collections.abc import Iterable
from datetime import timedelta
from itertools import chain
from pathlib import Path

from safebasket.contracts.board import BoardPayload, CompanyProfile, OfficialNotice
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
from safebasket.contracts.reference import City
from safebasket.contracts.tip import HealthTip, TipPayload

from .board import companies
from .places import Gazetteer


def band(score: int) -> Band:
    return "high" if score >= 60 else "medium" if score >= 30 else "low"


def describe(
    city: City, series: dict[str, Series], meta: MetaPayload
) -> tuple[CitySummary, Advice]:
    top = next(iter(series), None)
    score = series[top].today_score if top else 0
    peak = max((max(s.scores[TODAY : TODAY + 8]) for s in series.values()), default=0)
    summary = CitySummary(
        name=city.short,
        province=city.province.removesuffix("省").removesuffix("市"),
        today_max_score=score,
        peak_7d_score=peak,
        top_food=top,
        level=band(score),
    )
    groups = {
        level: [food for food, curve in series.items() if band(curve.today_score) == level]
        for level in ("high", "medium", "low")
    }
    if meta.degraded_notice:
        headline = meta.degraded_notice
    elif score >= 30:
        headline = f"{city.short}今日{top}模型指数{score}，请核对监管通报，避开涉事批次。"
    else:
        headline = "已收录报道未显示明显风险信号，不代表食品绝对安全。请留意当地监管通报。"
    advice = Advice(
        overall_level=summary.level,
        headline=headline,
        avoid_foods=groups["high"],
        caution_foods=groups["medium"],
        low_signal_foods=groups["low"],
    )
    return summary, advice


def reach_of(code: str, series: dict[str, Series], traces: dict[str, Trace]) -> dict[str, Reach]:
    reach: dict[str, Reach] = {}
    for food, curve in series.items():
        for point in chain.from_iterable(curve.point_explanations.values()):
            known = reach.get(point.event_id)
            if known is None or point.contribution_score > known.peak_score:
                route = traces[point.event_id].propagation_by_food[food]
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
    cities: dict[str, City],
    events: list[ActiveEvent],
    results: Iterable[tuple[City, dict[str, Series], dict[str, Trace]]],
    tip: HealthTip | None,
    notices: list[OfficialNotice],
    profiles: list[CompanyProfile],
) -> None:
    (out / "cities").mkdir()
    version = dict(Version(anchor_date=meta.anchor_date, data_version=meta.data_version))
    dates = [meta.anchor_date + timedelta(days=i) for i in range(-TODAY, TODAY + 1)]
    summaries: dict[str, CitySummary] = {}
    timeline: dict[str, dict[str, list[int]]] = defaultdict(dict)
    reached: dict[str, list[Reach]] = {event.event_id: [] for event in events}
    for city, series, traces in results:
        code = city.adcode
        if code in summaries or code not in cities:
            raise ValueError(f"Duplicate or unexpected city: {code}")
        summaries[code], advice = describe(city, series, meta)
        for food, curve in series.items():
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
    if cities.keys() != summaries.keys():
        raise ValueError("Missing city output")
    digests = [
        EventDigest(
            **dict(EventBrief.of(event)),
            event_id=event.event_id,
            foods=[food.name for food in event.released_foods],
            is_contained=event.confirmed_no_distribution,
            reach=sorted(reached[event.event_id], key=lambda r: (-r.peak_score, r.adcode)),
        )
        for event in sorted(events, key=lambda e: (e.incident_date, e.event_id), reverse=True)
    ]
    write(out / "summary.json", SummaryPayload(**version, cities=summaries))
    widest = dict(sorted(timeline.items(), key=lambda item: (-len(item[1]), item[0])))
    write(out / "timeline.json", TimelinePayload(**version, dates=dates, scores=widest))
    write(out / "events.json", EventsPayload(**version, events=digests))
    board = BoardPayload(
        **version,
        notices=sorted(notices, key=lambda n: (n.source.published_at, n.title), reverse=True),
        companies=companies(events, notices, profiles, Gazetteer(cities.values())),
    )
    write(out / "board.json", board)
    write(out / "health_tip.json", TipPayload(**version, tip=tip))
    write(out / "meta.json", meta)
