import rows from "./cities.json" with { type: "json" };

export type City = (typeof rows)[number];

export const CITIES: readonly City[] = rows;
export const DEFAULT_CITY = "110000";
const byCode = new Map(rows.map((city) => [city.adcode, city]));

export const isCovered = (adcode: string | null): adcode is string =>
  adcode !== null && byCode.has(adcode);

export function cityOf(adcode: string): City {
  const city = byCode.get(adcode);
  if (!city) throw new Error(`未收录的城市 ${adcode}`);
  return city;
}

export const nickname = (official: string): string =>
  CITIES.find((city) => official.startsWith(city.name))?.name ?? official;

export const isMunicipality = ({ adcode }: City): boolean => adcode.endsWith("0000");
