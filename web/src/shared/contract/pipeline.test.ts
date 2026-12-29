import { existsSync, readdirSync, readFileSync } from "node:fs";
import { expect, it } from "vitest";
import atlas from "@/shared/geo/atlas.json";
import { CITIES } from "@/shared/geo/cities";
import { citySchema, eventsSchema, metaSchema, timelineSchema } from "./risk";

const data = new URL("../../../public/data/", import.meta.url);
const read = (path: string): unknown => JSON.parse(readFileSync(new URL(path, data), "utf8"));

it("后端产物满足前端契约", () => {
  expect(existsSync(data), "先运行 npm run data").toBe(true);
  metaSchema.parse(read("meta.json"));
  const { events } = eventsSchema.parse(read("events.json"));
  const { scores } = timelineSchema.parse(read("timeline.json"));
  for (const file of readdirSync(new URL("cities/", data))) {
    const city = citySchema.parse(read(`cities/${file}`));
    for (const [food, series] of Object.entries(city.series)) {
      const national = scores[food as keyof typeof scores][city.adcode];
      expect(national ?? series.scores.map(() => 0)).toEqual(series.scores);
    }
    for (const id of Object.keys(city.events)) expect(events.map((e) => e.event_id)).toContain(id);
  }
});

it("地图与城市索引覆盖参考表全部城市", () => {
  const source = new URL("../../../../data_ref/cities_340.json", import.meta.url);
  const reference: { adcode: string }[] = JSON.parse(readFileSync(source, "utf8"));
  const expected = reference.map((city) => city.adcode).sort();
  expect(CITIES.map((city) => city.adcode).sort()).toEqual(expected);
  expect(Object.keys(atlas.cities).sort()).toEqual(expected);
  expect(atlas.seaLines.match(/M/g)).toHaveLength(10);
});
