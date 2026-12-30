import type { City } from "@/shared/geo/cities";
import { NATION, type Place, PROVINCES } from "@/shared/geo/places";

const REGION_QUERY_LENGTH = 2;
const normalize = (input: string) => input.trim().toLowerCase().replace(/[\s市省']/g, "");

function rank(city: City, query: string): number {
  if ([city.name, city.pinyin, city.initials].includes(query)) return 0;
  if (city.name.startsWith(query) || city.pinyin.startsWith(query)) return 1;
  if (city.initials.startsWith(query)) return 2;
  if (city.name.includes(query) || city.province.startsWith(query)) return 3;
  return Infinity;
}

export function searchCities(cities: readonly City[], input: string): City[] {
  const query = normalize(input);
  if (!query) return [];
  return cities
    .map((city) => ({ city, order: rank(city, query) }))
    .filter(({ order }) => order < Infinity)
    .sort((a, b) => a.order - b.order)
    .map(({ city }) => city);
}

export function searchRegions(input: string): Place[] {
  const query = normalize(input);
  if (query.length < REGION_QUERY_LENGTH) return [];
  return [NATION, ...PROVINCES].filter(({ name }) => normalize(name).startsWith(query));
}

export function groupByProvince(cities: readonly City[]): [string, City[]][] {
  const groups = new Map<string, City[]>();
  for (const city of cities) {
    const group = groups.get(city.province);
    if (group) group.push(city);
    else groups.set(city.province, [city]);
  }
  return [...groups];
}
