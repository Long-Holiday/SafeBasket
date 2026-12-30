import { DAYS } from "./risk";

export type Curves = ReadonlyMap<string, number[]>;

export const peaks = (curves: readonly number[][]): number[] =>
  Array.from({ length: DAYS }, (_, day) => Math.max(0, ...curves.map((scores) => scores[day] ?? 0)));

export const ranking = (curves: Curves, day: number): { adcode: string; score: number }[] =>
  [...curves]
    .map(([adcode, scores]) => ({ adcode, score: scores[day] ?? 0 }))
    .filter(({ score }) => score > 0)
    .sort((a, b) => b.score - a.score || a.adcode.localeCompare(b.adcode));
