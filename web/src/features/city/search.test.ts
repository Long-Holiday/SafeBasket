import { expect, it } from "vitest";
import { CITIES } from "@/shared/geo/cities";
import { searchCities } from "./search";

it.each([
  ["ty", "太原"],
  ["太原市", "太原"],
  ["Xi'an", "西安"],
  ["cq", "重庆"],
])("输入 %s 首选 %s", (input, name) => {
  expect(searchCities(CITIES, input)[0]?.name).toBe(name);
});
