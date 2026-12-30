import { existsSync, readdirSync, readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { expect, it } from "vitest";
import { CITIES, nearestCity } from "@/shared/geo/cities";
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

it("腾讯地图城市坐标与参考表逐城一致", () => {
  const source = new URL("../../../../data_ref/cities_340.json", import.meta.url);
  const reference = JSON.parse(readFileSync(source, "utf8"));
  const point = ({ adcode, lat, lon }: { adcode: string; lat: number; lon: number }) => [adcode, lat, lon];
  expect(CITIES).toHaveLength(340);
  expect(CITIES.map(point)).toEqual(reference.map(point));
  expect(gzipSync(JSON.stringify(CITIES)).byteLength).toBeLessThan(15 * 1024);
  expect(CITIES.filter((c) => nearestCity(c.lat, c.lon) !== c)).toEqual([]);
});

it("高纬度选城使用球面距离而非经纬度差平方和", () => {
  expect(nearestCity(49, 122.2).name).toBe("呼伦贝尔");
});
