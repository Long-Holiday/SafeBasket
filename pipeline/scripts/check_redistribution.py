import json
from collections.abc import Iterator

from safebasket.contracts.event import ActiveEvent
from safebasket.contracts.reference import NATION, Storage
from safebasket.model.graph_diffusion import Network
from safebasket.reference import ROOT, reference


def hidden_destinations() -> Iterator[tuple[ActiveEvent, Storage, str]]:
    path = ROOT / "data_ref/real_inspections/events.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        event = ActiveEvent.model_validate_json(line)
        if (
            event.origin_location == NATION
            or event.confirmed_no_distribution
            or event.supply_chain_level not in ("L3", "L4")
        ):
            continue
        named = {d.adcode for d in event.explicit_destinations} - {event.origin_location.adcode}
        if len(named) < 2:
            continue
        for target in sorted(named):
            remaining = [d for d in event.explicit_destinations if d.adcode != target]
            hidden = event.model_copy(update={"explicit_destinations": remaining})
            for storage in sorted(event.storages):
                yield hidden, storage, target


def main() -> None:
    cities, freight, params = reference(ROOT / "data_ref")
    cases = list(hidden_destinations())
    for enabled in (False, True):
        config = params.model_copy(update={"secondary_redistribution": enabled})
        network = Network(cities, freight, config)
        covered = candidates = 0
        for event, storage, target in cases:
            spread = network.spread(event, storage)
            inferred = {c for c, route in spread.items() if route.relation == "inferred"}
            covered += int(target in inferred)
            candidates += len(inferred)
        print(
            json.dumps(
                {
                    "secondary_redistribution": enabled,
                    "events": len({event.event_id for event, _, _ in cases}),
                    "hidden_destinations": len(cases),
                    "covered": covered,
                    "inferred_city_total": candidates,
                }
            )
        )


if __name__ == "__main__":
    main()
