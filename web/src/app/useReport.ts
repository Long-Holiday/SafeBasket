import { useEffect, useMemo, useState } from "react";
import * as z from "zod/mini";
import { type CitySnapshot, client } from "@/shared/api/client";
import { useResource } from "@/shared/api/useResource";
import { type RegionRisk, summarize } from "@/shared/contract/region";
import { citySchema, type Meta, metaSchema } from "@/shared/contract/risk";
import { placeOf } from "@/shared/geo/places";
import { recall, remember } from "@/shared/lib/storage";

const REFRESH_AFTER_MS = 30 * 60_000;
const snapshotSchema = z.object({ meta: metaSchema, city: citySchema });

type Report = (CitySnapshot & { region?: never }) | { meta: Meta; region: RegionRisk; city?: never };

export const riskIn = (report: Report) => report.city ?? report.region;

function lastSeen(adcode: string): Report | undefined {
  try {
    const { success, data } = z.safeParse(snapshotSchema, JSON.parse(recall("snapshot") ?? "null"));
    return success && data.city.adcode === adcode ? data : undefined;
  } catch {
    return undefined;
  }
}

async function load(adcode: string): Promise<Report> {
  if (placeOf(adcode).level === "city") {
    const snapshot = await client.city(adcode);
    remember("snapshot", JSON.stringify(snapshot));
    return snapshot;
  }
  const { meta, timeline, events } = await client.nation();
  return { meta, region: summarize(adcode, timeline, events) };
}

export function useReport(adcode: string) {
  const [round, setRound] = useState(0);
  const cached = useMemo(() => lastSeen(adcode), [adcode]);
  const live = useResource(`${adcode}-${round}`, () => load(adcode));

  useEffect(() => {
    const loadedAt = Date.now();
    const revisit = () => {
      if (document.visibilityState !== "visible" || Date.now() - loadedAt < REFRESH_AFTER_MS) return;
      client.refresh();
      setRound((value) => value + 1);
    };
    document.addEventListener("visibilitychange", revisit);
    return () => document.removeEventListener("visibilitychange", revisit);
  }, [round, adcode]);

  const fresh = live.data && riskIn(live.data).adcode === adcode ? live.data : undefined;
  return {
    report: fresh ?? cached ?? (live.failed ? undefined : live.data),
    pending: live.pending,
    failed: live.failed,
    retry: () => {
      client.refresh();
      setRound(round + 1);
    },
  };
}
