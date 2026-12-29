import { useCallback, useEffect, useState } from "react";
import { DEFAULT_CITY, isCovered } from "@/shared/geo/cities";
import { recall, remember } from "@/shared/lib/storage";

const RECENT_LIMIT = 6;

function resolve(): { adcode: string; chosen: boolean } {
  const shared = new URLSearchParams(location.search).get("city");
  const saved = recall("default_city");
  const adcode = [shared, saved].find((code) => isCovered(code ?? null));
  return { adcode: adcode ?? DEFAULT_CITY, chosen: Boolean(adcode) };
}

export const recentCities = (): string[] =>
  (recall("recent_cities") ?? "").split(",").filter(isCovered);

export const linkTo = (adcode: string): string => {
  const url = new URL(location.pathname, location.origin);
  url.searchParams.set("city", adcode);
  return url.href;
};

export function useCity() {
  const [city, setCity] = useState(resolve);

  useEffect(() => {
    if (!city.chosen) return;
    remember("default_city", city.adcode);
    const others = recentCities().filter((code) => code !== city.adcode);
    remember("recent_cities", [city.adcode, ...others].slice(0, RECENT_LIMIT).join());
  }, [city]);

  useEffect(() => {
    const sync = () => setCity(resolve());
    addEventListener("popstate", sync);
    return () => removeEventListener("popstate", sync);
  }, []);

  const choose = useCallback((adcode: string) => {
    history.pushState(null, "", linkTo(adcode));
    setCity({ adcode, chosen: true });
  }, []);

  return { ...city, choose };
}
