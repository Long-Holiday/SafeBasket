import { expect, it } from "vitest";
import { DAYS, FOODS, type Food, type Series, TODAY } from "@/shared/contract/risk";
import { outlook, verdict } from "./verdict";

const dates = Array.from({ length: DAYS }, (_, i) =>
  new Date(Date.UTC(2026, 11, 15 + i)).toISOString().slice(0, 10),
);

function outlookFor(today: number, ahead: (offset: number) => number) {
  const scores = dates.map((_, i) => (i < TODAY ? 0 : i === TODAY ? today : ahead(i - TODAY)));
  const series = Object.fromEntries(
    FOODS.map((food) => [food, { scores: food === "aquatic" ? scores : dates.map(() => 0) }]),
  ) as unknown as Record<Food, Series>;
  return outlook(series, dates);
}

it("首屏只说影响决定的变化，升级优先于回落", () => {
  expect(outlookFor(0, () => 29)).toBeNull();
  expect(outlookFor(10, (n) => (n === 3 ? 45 : 0))).toBe("预计1月1日起升到“留心”");
  expect(outlookFor(55, (n) => (n === 1 ? 60 : 0))).toBe("预计12月30日起升到“暂避”");
  expect(outlookFor(70, (n) => 70 - n * 10)).toBe("预计1月3日起回落到平稳");
  expect(outlookFor(70, () => 30)).toBe("预计未来两周仍需留意");
});

it("结论同时覆盖暂避与留心两类食材", () => {
  const advice = {
    overall_level: "high" as const,
    headline: "",
    avoid_categories: ["frozen_pork" as const],
    caution_categories: ["fresh_pork" as const, "aquatic" as const],
    safe_categories: [],
  };
  expect(verdict(advice).join("")).toBe("冻猪肉先别买，鲜猪肉、水产挑着买");
});
