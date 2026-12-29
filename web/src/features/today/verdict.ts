import { type CityRisk, FOODS, type Food, type Series, TODAY } from "@/shared/contract/risk";
import { BANDS, bandOf, FOOD_NAMES } from "@/shared/contract/wording";
import { monthDay } from "@/shared/lib/date";

const advise = (foods: Food[], action: string): string[] =>
  foods.length
    ? [...foods.map((food, i) => FOOD_NAMES[food] + (i < foods.length - 1 ? "、" : "")), action]
    : [];

export function verdict({ avoid_categories, caution_categories }: CityRisk["daily_advice"]): string[] {
  const avoid = advise(avoid_categories, caution_categories.length ? "先别买，" : "先别买");
  const phrases = [...avoid, ...advise(caution_categories, "挑着买")];
  return phrases.length ? phrases : ["今天没有", "明显风险信号"];
}

export function outlook(series: Record<Food, Series>, dates: string[]): string | null {
  const daily = dates.map((_, index) =>
    Math.max(...FOODS.map((food) => series[food].scores[index] ?? 0)),
  );
  const now = BANDS[bandOf(daily[TODAY] ?? 0)].floor;
  const ahead = daily.slice(TODAY + 1);
  const dateAt = (offset: number) => monthDay(dates[TODAY + 1 + offset] ?? "");

  const rise = ahead.findIndex((score) => BANDS[bandOf(score)].floor > now);
  if (rise >= 0) return `预计${dateAt(rise)}起升到“${BANDS[bandOf(ahead[rise] ?? 0)].label}”`;
  if (now === BANDS.low.floor) return null;
  const calm = ahead.findLastIndex((score) => score >= BANDS.medium.floor) + 1;
  return calm === ahead.length ? "预计未来两周仍需留意" : `预计${dateAt(calm)}起回落到平稳`;
}
