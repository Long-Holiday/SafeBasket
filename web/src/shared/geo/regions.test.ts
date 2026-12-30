import { expect, it } from "vitest";
import { CITIES } from "./cities";
import { REGIONS, regionAt } from "./regions";

it("340 城各有区划，除三沙中心位于海面外，城市中心都落在自己的区划内", () => {
  expect([...REGIONS.keys()].toSorted()).toEqual(CITIES.map(({ adcode }) => adcode).toSorted());
  expect(CITIES.filter(({ adcode, lat, lon }) => regionAt(lat, lon) !== adcode).map(({ name }) => name)).toEqual(["三沙"]);
});

it("简化边界时保留离岛", () => {
  const parts = (adcode: string) => REGIONS.get(adcode)?.length;
  expect({ 舟山: parts("330900"), 三沙: parts("460300") }).toEqual({ 舟山: 92, 三沙: 112 });
  expect(regionAt(24.46, 118.1)).toBe("350200");
});

it.each([
  ["香港", 22.38, 114.14],
  ["台北", 25.04, 121.55],
  ["省直管神农架", 31.74, 110.67],
  ["东海海面", 29, 125],
])("%s不归入任何收录城市", (_, lat, lon) => {
  expect(regionAt(lat, lon)).toBeNull();
});
