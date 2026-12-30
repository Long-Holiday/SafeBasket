import { useCallback, useEffect, useState } from "react";
import { DEFAULT_CITY } from "@/shared/geo/cities";
import { isPlace, placeOf } from "@/shared/geo/places";
import { recall, remember } from "@/shared/lib/storage";

const RECENT_LIMIT = 6;

function resolve(): { adcode: string; chosen: boolean } {
  const shared = new URLSearchParams(location.search).get("city");
  const saved = recall("default_city");
  const adcode = [shared, saved].find((code) => isPlace(code ?? null));
  return { adcode: adcode ?? DEFAULT_CITY, chosen: Boolean(adcode) };
}

export const recentPlaces = (): string[] =>
  (recall("recent_cities") ?? "").split(",").filter(isPlace);

export const linkTo = (adcode: string): string => {
  const url = new URL(location.pathname, location.origin);
  url.searchParams.set("city", adcode);
  return url.href;
};

export function usePlace() {
  const [current, setCurrent] = useState(resolve);

  useEffect(() => {
    if (!current.chosen) return;
    remember("default_city", current.adcode);
    const others = recentPlaces().filter((code) => code !== current.adcode);
    remember("recent_cities", [current.adcode, ...others].slice(0, RECENT_LIMIT).join());
  }, [current]);

  useEffect(() => {
    const sync = () => setCurrent(resolve());
    addEventListener("popstate", sync);
    return () => removeEventListener("popstate", sync);
  }, []);

  const choose = useCallback((adcode: string) => {
    history.pushState(null, "", linkTo(adcode));
    setCurrent({ adcode, chosen: true });
  }, []);

  return { place: placeOf(current.adcode), chosen: current.chosen, choose };
}
