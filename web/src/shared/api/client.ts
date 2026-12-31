import type * as z from "zod/mini";
import {
  type CityRisk,
  type Meta,
  boardSchema,
  citySchema,
  eventsSchema,
  healthTipSchema,
  metaSchema,
  timelineSchema,
} from "@/shared/contract/risk";

type Fetcher = (url: string, init?: RequestInit) => Promise<Response>;
type Versioned = { data_version: string };

export interface CitySnapshot {
  meta: Meta;
  city: CityRisk;
}

export function createClient(fetcher: Fetcher) {
  let current: Promise<Meta> | null = null;

  async function read<T>(schema: z.ZodMiniType<T>, url: string, init?: RequestInit): Promise<T> {
    const response = await fetcher(url, init);
    if (!response.ok) throw new Error(`${url} 返回 ${response.status}`);
    return schema.parse(await response.json());
  }

  function meta(): Promise<Meta> {
    current ??= read(metaSchema, "/data/meta.json", { cache: "no-cache" }).catch((error) => {
      current = null;
      throw error;
    });
    return current;
  }

  async function versioned<T extends Versioned>(
    schema: z.ZodMiniType<T>,
    path: string,
  ): Promise<{ meta: Meta; payload: T }> {
    for (let attempt = 0; attempt < 2; attempt++) {
      const pointer = await meta();
      const payload = await read(schema, `/data/${path}.json?v=${pointer.data_version}`);
      if (payload.data_version === pointer.data_version) return { meta: pointer, payload };
      current = null;
    }
    throw new Error("数据正在更新");
  }

  return {
    refresh() {
      current = null;
    },
    async city(adcode: string): Promise<CitySnapshot> {
      const { meta, payload } = await versioned(citySchema, `cities/${adcode}`);
      return { meta, city: payload };
    },
    async board() {
      return (await versioned(boardSchema, "board")).payload;
    },
    async healthTip() {
      return (await versioned(healthTipSchema, "health_tip")).payload.tip;
    },
    async nation() {
      const [timeline, events] = await Promise.all([
        versioned(timelineSchema, "timeline"),
        versioned(eventsSchema, "events"),
      ]);
      return { meta: timeline.meta, timeline: timeline.payload, events: events.payload.events };
    },
  };
}

export const client = createClient((url, init) => fetch(url, init));
