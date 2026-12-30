import { CITIES, isMunicipality } from "./cities";

export type Level = "nation" | "province" | "city";
export interface Place {
  adcode: string;
  name: string;
  level: Level;
}

const AUTONOMOUS = new Set(["15", "45", "54", "64", "65"]);
const prefixOf = (adcode: string) => adcode.slice(0, 2);

export const NATION: Place = { adcode: "100000", name: "全国", level: "nation" };

const provinces = new Map(
  CITIES.filter((city) => !isMunicipality(city)).map(({ adcode, province }) => {
    const prefix = prefixOf(adcode);
    const name = province + (AUTONOMOUS.has(prefix) ? "全区" : "全省");
    return [prefix, { adcode: `${prefix}0000`, name, level: "province" } satisfies Place];
  }),
);

export const PROVINCES: readonly Place[] = [...provinces.values()];

const places = new Map<string, Place>(
  [
    NATION,
    ...PROVINCES,
    ...CITIES.map(({ adcode, name }): Place => ({ adcode, name, level: "city" })),
  ].map((place) => [place.adcode, place]),
);

export const isPlace = (adcode: string | null): adcode is string =>
  adcode !== null && places.has(adcode);

export function placeOf(adcode: string): Place {
  const place = places.get(adcode);
  if (!place) throw new Error(`未收录的地区 ${adcode}`);
  return place;
}

export const provinceOf = (adcode: string): Place | undefined => provinces.get(prefixOf(adcode));

export function widerThan({ adcode, level }: Place): Place[] {
  if (level === "nation") return [];
  const province = level === "city" ? provinceOf(adcode) : undefined;
  return province ? [province, NATION] : [NATION];
}

export function covers({ adcode, level }: Place, city: string): boolean {
  if (level === "nation") return true;
  return level === "city" ? adcode === city : prefixOf(adcode) === prefixOf(city);
}
