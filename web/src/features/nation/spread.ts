import { type Curves, peaks } from "@/shared/contract/curves";
import type { Timeline } from "@/shared/contract/risk";
import type { Scale } from "@/shared/map/scale";

export const RISK_SCALE: Scale = [
  { floor: 0, label: "无信号" },
  { floor: 1, label: "1–9" },
  { floor: 10, label: "10–29" },
  { floor: 30, label: "30–59 留心" },
  { floor: 60, label: "60 以上 暂避" },
];

export function mergeCurves(timeline: Timeline, food: string | null): Curves {
  const curves = new Map<string, number[]>();
  for (const key of food ? [food] : Object.keys(timeline.scores)) {
    for (const [adcode, scores] of Object.entries(timeline.scores[key] ?? {})) {
      const known = curves.get(adcode);
      curves.set(adcode, known ? peaks([known, scores]) : scores);
    }
  }
  return curves;
}

export const scoresOn = (curves: Curves, day: number): ReadonlyMap<string, number> =>
  new Map([...curves].map(([adcode, scores]) => [adcode, scores[day] ?? 0]));
