import type { Timeline } from "@/shared/contract/risk";

export type Curves = ReadonlyMap<string, number[]>;
export const TONES = [
  { floor: 0, label: "无信号" },
  { floor: 1, label: "1–9" },
  { floor: 10, label: "10–29" },
  { floor: 30, label: "30–59 留心" },
  { floor: 60, label: "60 以上 暂避" },
] as const;

export const toneOf = (score: number): number =>
  TONES.findLastIndex(({ floor }) => score >= floor);

export function mergeCurves(timeline: Timeline, food: string | null): Curves {
  const curves = new Map<string, number[]>();
  for (const key of food ? [food] : Object.keys(timeline.scores)) {
    for (const [adcode, scores] of Object.entries(timeline.scores[key] ?? {})) {
      const known = curves.get(adcode);
      curves.set(adcode, known ? scores.map((s, i) => Math.max(s, known[i] ?? 0)) : scores);
    }
  }
  return curves;
}

export const scoreOn = (curves: Curves, adcode: string, day: number): number =>
  curves.get(adcode)?.[day] ?? 0;

export const ranking = (curves: Curves, day: number): { adcode: string; score: number }[] =>
  [...curves]
    .map(([adcode, scores]) => ({ adcode, score: scores[day] ?? 0 }))
    .filter(({ score }) => score > 0)
    .sort((a, b) => b.score - a.score || a.adcode.localeCompare(b.adcode));
