import argparse
import json
from datetime import date

from benchmark_risk_model import load_real_dataset

from safebasket.contracts.output import TODAY
from safebasket.model.graph_diffusion import Network
from safebasket.model.impulse_curve import event_signal
from safebasket.reference import ROOT, reference


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare relative signals with/without control decay"
    )
    parser.add_argument("event_id")
    parser.add_argument("window_center", type=date.fromisoformat)
    args = parser.parse_args()
    events, _, _, _ = load_real_dataset(ROOT / "data_ref/real_inspections")
    event = next((e for e in events if e.event_id == args.event_id), None)
    if not event or not event.is_seized_or_recalled or event.confirmed_no_distribution:
        parser.error("Expected a controlled event with possible distribution")
    cities, freight, params = reference(ROOT / "data_ref")
    network = Network(cities, freight, params)
    for storage in sorted({food.storage for food in event.foods}):
        paths = network.spread_with_variance(event, storage)
        routes = [path.propagation for path in paths.values()]
        variances = [path.transit_variance for path in paths.values()]
        scenarios = {
            "city_evidence": event,
            "uniform_decay": event.model_copy(
                update={"explicit_destinations": [], "destination_control_sources": {}}
            ),
            "no_decay": event.model_copy(
                update={
                    "is_seized_or_recalled": False,
                    "exposure_or_seizure_date": None,
                    "destination_control_sources": {},
                }
            ),
        }
        for policy, scenario in scenarios.items():
            signal = event_signal(scenario, storage, routes, params, args.window_center, variances)
            values = signal.values
            peaks = values.max(axis=1)
            print(
                json.dumps(
                    {
                        "event_id": event.event_id,
                        "storage": storage,
                        "control_policy": policy,
                        "window_center": args.window_center.isoformat(),
                        "radius_days": TODAY,
                        "modeled_cities": len(paths),
                        "peak_signal_at_least_0.05": int((peaks >= 0.05).sum()),
                        "named_cities": {
                            cities[code].short: {
                                "peak": round(float(peaks[i]), 5),
                                "end": round(float(values[i, -1]), 5),
                                "physical_end": round(float(signal.physical[i, -1]), 5),
                                "unresolved_end": round(float(signal.unresolved[i, -1]), 5),
                            }
                            for i, code in enumerate(paths)
                            if routes[i].relation != "inferred"
                        },
                    },
                    ensure_ascii=False,
                )
            )


if __name__ == "__main__":
    main()
