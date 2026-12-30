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
      const national = scores[food]?.[city.adcode];
      expect(national).toEqual(series.scores);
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
});

it("全国图保留 DataV.GeoAtlas 的台湾省、钓鱼岛及其附属岛屿、三沙市和海上界线", () => {
  const rings = (path: string) => path.match(/M[^M]+z/g)?.length ?? 0;
  expect(rings(atlas.taiwan)).toBeGreaterThanOrEqual(11);
  expect(rings(atlas.diaoyu)).toBeGreaterThanOrEqual(3);
  expect(rings(atlas.cities["460300"])).toBeGreaterThanOrEqual(112);
  expect(rings(atlas.seaLines)).toBe(10);
});
