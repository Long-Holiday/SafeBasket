import { peaks } from "@/shared/contract/curves";
import { type CityRisk, TODAY } from "@/shared/contract/risk";
import { BANDS, bandOf } from "@/shared/contract/wording";
import { monthDay } from "@/shared/lib/date";

const NAMED = 3;
export const QUIET = ["今天没有", "明显风险信号"];

function advise(foods: string[], action: string): string[] {
  if (!foods.length) return [];
  const named = foods.slice(0, NAMED);
  const rest = foods.length > NAMED ? `等${foods.length}种` : "";
  return [...named.map((food, i) => food + (i < named.length - 1 ? "、" : rest)), action];
}

export function verdict({ avoid_foods, caution_foods }: CityRisk["daily_advice"]): string[] {
  const avoid = advise(avoid_foods, caution_foods.length ? "先别买，" : "先别买");
  const phrases = [...avoid, ...advise(caution_foods, "挑着买")];
  return phrases.length ? phrases : QUIET;
}

export function outlook(series: Record<string, { scores: number[] }>, dates: string[]): string | null {
  const daily = peaks(Object.values(series).map(({ scores }) => scores));
  const now = BANDS[bandOf(daily[TODAY] ?? 0)].floor;
  const ahead = daily.slice(TODAY + 1);
  const dateAt = (offset: number) => monthDay(dates[TODAY + 1 + offset] ?? "");

  const rise = ahead.findIndex((score) => BANDS[bandOf(score)].floor > now);
  if (rise >= 0) return `预计${dateAt(rise)}起升到“${BANDS[bandOf(ahead[rise] ?? 0)].label}”`;
  if (now === BANDS.low.floor) return null;
  const calm = ahead.findLastIndex((score) => score >= BANDS.medium.floor) + 1;
  return calm === ahead.length ? "预计未来两周仍需留意" : `预计${dateAt(calm)}起回落到平稳`;
}
