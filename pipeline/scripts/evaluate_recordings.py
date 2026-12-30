import argparse
import hashlib
import json
from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, TypeAdapter

from safebasket.contracts.event import FoodName, Link, Report
from safebasket.contracts.reference import Adcode, City
from safebasket.extract.prefilter import Rules
from safebasket.pipeline import gather
from safebasket.recording import Replay
from safebasket.reference import ROOT, reference


class Review(BaseModel):
    source: Link
    submitted: bool = True
    origin_adcode: Adcode | None
    incident_date: date | None
    primary_food: FoodName | None
    destinations: list[Adcode]


def score(labels: dict[str, Review], reports: list[Report]) -> dict[str, object]:
    selected = {s.url: r for r in reversed(reports) for s in r.media_sources if s.url in labels}
    positives = {url for url, label in labels.items() if label.origin_adcode}
    hits = positives & selected.keys()
    exact = {
        url
        for url in hits
        if labels[url].origin_adcode == selected[url].origin_location.adcode
        and labels[url].incident_date == selected[url].incident_date
        and labels[url].primary_food == selected[url].food_names[0]
        and set(labels[url].destinations) == {d.adcode for d in selected[url].explicit_destinations}
    }
    return {
        "tp": len(hits),
        "fp": len(selected) - len(hits),
        "fn": len(positives) - len(hits),
        "tn": len(labels) - len(positives | selected.keys()),
        "precision": round(len(hits) / len(selected), 4) if selected else None,
        "recall": round(len(hits) / len(positives), 4) if positives else None,
        "exact_fields": len(exact),
        "false_positives": sorted(selected.keys() - positives),
        "missed": sorted(positives - selected.keys()),
        "field_mismatches": sorted(hits - exact),
    }


def evaluate(path: Path, cities: dict[str, City], rules: Rules) -> dict[str, object]:
    reviews = TypeAdapter(list[Review]).validate_json((path / "review.json").read_bytes())
    labels = {item.source: item for item in reviews if item.submitted}
    if not labels or len(labels) != sum(r.submitted for r in reviews):
        raise ValueError(f"Missing or duplicate labels in {path}")
    recorded: list[Report] = []
    current: list[Report] = []
    calls = tokens = used_calls = used_tokens = 0
    keys: set[str] = set()
    for inputs in sorted(path.rglob("inputs.json")):
        directory = inputs.parent
        replay = Replay(directory, cities)
        keys.update(replay.responses)
        recorded.extend(
            TypeAdapter(list[Report]).validate_json((directory / "reports.json").read_bytes())
        )
        for attempts in replay.responses.values():
            calls += len(attempts)
            tokens += sum(
                (r["response"].get("usage") or {}).get("total_tokens", 0) for r in attempts
            )
        state = replay.inputs.state
        reports, status = gather(state, cities, rules, replay.inputs.now, None, replay=replay)
        if state.pending:
            raise ValueError(f"Incomplete replay in {directory}: {status}")
        current.extend(reports)
        used_calls += replay.calls
        used_tokens += replay.tokens
    if any(hashlib.sha256(url.encode()).hexdigest() not in keys for url in labels):
        raise ValueError(f"Labels without matching model responses in {path}")
    return {
        "articles": len(labels),
        "recorded": {"calls": calls, "tokens": tokens, **score(labels, recorded)},
        "replay": {"calls": used_calls, "tokens": used_tokens, **score(labels, current)},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare labeled news extractions offline")
    parser.add_argument("directories", type=Path, nargs="+")
    options = parser.parse_args()
    ref = ROOT / "data_ref"
    cities = reference(ref)[0]
    rules = Rules.model_validate(yaml.safe_load((ref / "rss_queries.yaml").read_bytes()))
    results = {str(p): evaluate(p, cities, rules) for p in options.directories}
    print(json.dumps(results, indent=2, ensure_ascii=False))
