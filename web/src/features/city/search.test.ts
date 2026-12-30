import { expect, it } from "vitest";
import { CITIES } from "@/shared/geo/cities";
import { searchCities, searchRegions } from "./search";

it.each([
  ["ty", "太原"],
  ["太原市", "太原"],
  ["Xi'an", "西安"],
  ["cq", "重庆"],
])("输入 %s 首选 %s", (input, name) => {
  expect(searchCities(CITIES, input)[0]?.name).toBe(name);
});

it.each([
  ["全国", ["全国"]],
  ["山东省", ["山东全省"]],
  ["广西", ["广西全区"]],
  ["北京市", []],
  ["河", []],
])("输入 %s 给出汇总 %j", (input, names) => {
  expect(searchRegions(input).map(({ name }) => name)).toEqual(names);
});
