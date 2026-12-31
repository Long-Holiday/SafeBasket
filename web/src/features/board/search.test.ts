import { expect, it } from "vitest";
import type { Company } from "@/shared/contract/risk";
import { matching } from "./search";

const company = (name: string, food: string, product: string): Company => ({
  name,
  adcode: null,
  foods: [food],
  failures: [],
  products: [product],
  products_url: null,
  mentions: [],
});
const companies = [company("海味食品厂", "鱿鱼丝", "虾干"), company("惠民超市", "芒果", "香蕉")];

it("按企业名、涉及食品和代表食品查找，多个词须同时命中", () => {
  const names = (query: string) => matching(companies, query).map((item) => item.name);
  expect(names(" ")).toHaveLength(2);
  expect(names("惠民 芒果")).toEqual(["惠民超市"]);
  expect(names("虾干")).toEqual(["海味食品厂"]);
  expect(names("惠民 虾干")).toEqual([]);
});
