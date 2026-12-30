import { expect, it } from "vitest";
import { type CityRisk, DAYS, TODAY } from "@/shared/contract/risk";
import { outlook, verdict } from "./verdict";

const dates = Array.from({ length: DAYS }, (_, i) =>
  new Date(Date.UTC(2026, 11, 15 + i)).toISOString().slice(0, 10),
);

function outlookFor(today: number, ahead: (offset: number) => number) {
  const scores = dates.map((_, i) => (i < TODAY ? 0 : i === TODAY ? today : ahead(i - TODAY)));
  const series = { 牛蛙: { scores }, 菠菜: { scores: dates.map(() => 0) } } as unknown as CityRisk["series"];
  return outlook(series, dates);
}

it("首屏只说影响决定的变化，升级优先于回落", () => {
  expect(outlookFor(0, () => 29)).toBeNull();
  expect(outlookFor(10, (n) => (n === 3 ? 45 : 0))).toBe("预计1月1日起升到“留心”");
  expect(outlookFor(55, (n) => (n === 1 ? 60 : 0))).toBe("预计12月30日起升到“暂避”");
  expect(outlookFor(70, (n) => 70 - n * 10)).toBe("预计1月3日起回落到平稳");
  expect(outlookFor(70, () => 30)).toBe("预计未来两周仍需留意");
});

it("结论同时覆盖暂避与留心的食材，过多时只点名前三种", () => {
  const advice = {
    overall_level: "high" as const,
    headline: "",
    avoid_foods: ["冻猪肉"],
    caution_foods: ["鲜猪肉", "牛蛙"],
    low_signal_foods: [],
  };
  expect(verdict(advice).join("")).toBe("冻猪肉先别买，鲜猪肉、牛蛙挑着买");
  const crowded = { ...advice, caution_foods: ["鲜猪肉", "牛蛙", "番茄", "菠菜"] };
  expect(verdict(crowded).join("")).toBe("冻猪肉先别买，鲜猪肉、牛蛙、番茄等4种挑着买");
});
