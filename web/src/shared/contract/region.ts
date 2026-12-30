import { covers, placeOf } from "@/shared/geo/places";
import { type Curves, peaks } from "./curves";
import { type Band, type NationalEvent, type Timeline, TODAY } from "./risk";
import { bandOf } from "./wording";

export interface RegionFood {
  today_score: number;
  scores: number[];
  cities: Curves;
}

export interface RegionRisk {
  adcode: string;
  anchor_date: string;
  dates: string[];
  levels: Record<Band, number>;
  series: Record<string, RegionFood>;
  events: NationalEvent[];
}

export function summarize(adcode: string, timeline: Timeline, events: NationalEvent[]): RegionRisk {
  const place = placeOf(adcode);
  const highest = new Map<string, number>();
  const foods: [string, RegionFood][] = [];
  for (const [food, byCity] of Object.entries(timeline.scores)) {
    const cities = new Map(Object.entries(byCity).filter(([city]) => covers(place, city)));
    const scores = peaks([...cities.values()]);
    if (!Math.max(...scores)) continue;
    foods.push([food, { today_score: scores[TODAY] ?? 0, scores, cities }]);
    for (const [city, curve] of cities) {
      highest.set(city, Math.max(highest.get(city) ?? 0, curve[TODAY] ?? 0));
    }
  }
  foods.sort(
    ([a, x], [b, y]) =>
      y.today_score - x.today_score ||
      Math.max(...y.scores) - Math.max(...x.scores) ||
      a.localeCompare(b),
  );
  const levels: RegionRisk["levels"] = { low: 0, medium: 0, high: 0 };
  for (const score of highest.values()) levels[bandOf(score)] += 1;
  return {
    adcode,
    anchor_date: timeline.anchor_date,
    dates: timeline.dates,
    levels,
    series: Object.fromEntries(foods),
    events: events.filter(({ reach }) => reach.some((item) => covers(place, item.adcode))),
  };
}
