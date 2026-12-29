import { useEffect, useMemo, useState } from "react";
import * as z from "zod/mini";
import { type CitySnapshot, client } from "@/shared/api/client";
import { useResource } from "@/shared/api/useResource";
import { citySchema, metaSchema } from "@/shared/contract/risk";
import { recall, remember } from "@/shared/lib/storage";

const REFRESH_AFTER_MS = 30 * 60_000;
const snapshotSchema = z.object({ meta: metaSchema, city: citySchema });

function lastSeen(adcode: string): CitySnapshot | undefined {
  try {
    const { success, data } = z.safeParse(snapshotSchema, JSON.parse(recall("snapshot") ?? "null"));
    return success && data.city.adcode === adcode ? data : undefined;
  } catch {
    return undefined;
  }
}

export function useCityRisk(adcode: string) {
  const [round, setRound] = useState(0);
  const cached = useMemo(() => lastSeen(adcode), [adcode]);
  const live = useResource(`${adcode}-${round}`, async () => {
    const snapshot = await client.city(adcode);
    remember("snapshot", JSON.stringify(snapshot));
    return snapshot;
  });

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

  const fresh = live.data?.city.adcode === adcode ? live.data : undefined;
  return {
    snapshot: fresh ?? cached ?? (live.failed ? undefined : live.data),
    pending: live.pending,
    failed: live.failed,
    retry: () => {
      client.refresh();
      setRound(round + 1);
    },
  };
}
