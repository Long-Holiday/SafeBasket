import { expect, it } from "vitest";
import { summarize } from "./region";
import { DAYS, type NationalEvent, type Timeline, TODAY } from "./risk";

const curve = (today: number, later = 0) =>
  Array.from({ length: DAYS }, (_, day) => (day === TODAY ? today : day > TODAY ? later : 0));

const timeline: Timeline = {
  schema_version: "2.0",
  data_version: "v",
  anchor_date: "2026-12-30",
  dates: [],
  scores: {
    大米: { "370100": curve(10, 50), "371300": curve(35), "440100": curve(80) },
    花生油: { "371300": curve(65) },
    腊肠: { "440100": curve(70) },
    葱: { "370100": curve(0) },
  },
};
const reaching = (event_id: string, adcode: string) =>
  ({ event_id, reach: [{ adcode }] }) as unknown as NationalEvent;
const events = [reaching("山东", "371300"), reaching("广东", "440100")];

it("全省汇总只取本省城市，逐日取最高分，并按城市最高食材计数", () => {
  const region = summarize("370000", timeline, events);
  expect(Object.keys(region.series)).toEqual(["花生油", "大米"]);
  expect(region.series["大米"]?.scores).toEqual(curve(35, 50));
  expect([...(region.series["大米"]?.cities.keys() ?? [])]).toEqual(["370100", "371300"]);
  expect(region.levels).toEqual({ low: 1, medium: 0, high: 1 });
  expect(region.events.map(({ event_id }) => event_id)).toEqual(["山东"]);
});

it("全国汇总覆盖所有城市", () => {
  const region = summarize("100000", timeline, events);
  expect(Object.entries(region.series).map(([food, { today_score }]) => [food, today_score])).toEqual([
    ["大米", 80],
    ["腊肠", 70],
    ["花生油", 65],
  ]);
  expect(region.levels).toEqual({ low: 1, medium: 0, high: 2 });
  expect(region.events).toHaveLength(2);
});
