from collections.abc import Iterable
from datetime import timedelta
from pathlib import Path

from safebasket.contracts.output import (
    TODAY,
    Advice,
    Band,
    CityRiskPayload,
    CitySummary,
    MetaPayload,
    Series,
    SummaryPayload,
    Trace,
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


def emit(
    out: Path,
    meta: MetaPayload,
    expected: set[str],
    results: Iterable[tuple[City, dict[Food, Series], dict[str, Trace]]],
) -> None:
    (out / "cities").mkdir()
    dates = [meta.anchor_date + timedelta(days=i) for i in range(-14, 15)]
    summaries: dict[str, CitySummary] = {}
    for city, series, traces in results:
        code = city.adcode
        if code in summaries or code not in expected:
            raise ValueError(f"Duplicate or unexpected city: {code}")
        summaries[code], advice = describe(city, series, meta)
        payload = CityRiskPayload(
            adcode=code,
            city_name=city.city,
            province_name=city.province,
            anchor_date=meta.anchor_date,
            data_version=meta.data_version,
            dates=dates,
            daily_advice=advice,
            events=traces,
            series=series,
        )
        path = out / "cities" / f"{code}.json"
        path.write_text(payload.model_dump_json(), encoding="utf-8")
        CityRiskPayload.model_validate_json(path.read_bytes())
    if expected != summaries.keys():
        raise ValueError("Missing city output")
    summary = SummaryPayload(
        anchor_date=meta.anchor_date, data_version=meta.data_version, cities=summaries
    )
    (out / "summary.json").write_text(summary.model_dump_json(), encoding="utf-8")
    (out / "meta.json").write_text(meta.model_dump_json(), encoding="utf-8")
