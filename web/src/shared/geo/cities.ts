import rows from "./cities.json";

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

const radians = Math.PI / 180;

export function nearestCity(lat: number, lng: number): City {
  const cosLat = Math.cos(lat * radians);
  let best = Infinity;
  let nearest = cityOf(DEFAULT_CITY);
  for (const city of CITIES) {
    const dLat = (city.lat - lat) * radians;
    const dLng = (city.lon - lng) * radians;
    const haversine = Math.sin(dLat / 2) ** 2
      + cosLat * Math.cos(city.lat * radians) * Math.sin(dLng / 2) ** 2;
    if (haversine < best) {
      best = haversine;
      nearest = city;
    }
  }
  return nearest;
}

export const nickname = (official: string): string =>
  CITIES.find((city) => official.startsWith(city.name))?.name ?? official;

export const isMunicipality = (city: City): boolean => city.name === city.province;
