import * as z from "zod/mini";

export const DAYS = 29;
export const TODAY = 14;

const score = z.int().check(z.gte(0), z.lte(100));
const scores = z.array(score).check(z.length(DAYS));
const day = z.iso.date();
const dates = z.array(day).check(z.length(DAYS));
const adcode = z.string().check(z.regex(/^[1-9]\d{5}$/));
const unit = z.number().check(z.gte(0), z.lte(1));
const food = z.string().check(z.minLength(1));
const band = z.enum(["low", "medium", "high"]);
const relation = z.enum(["local", "explicit_destination", "inferred"]);
const version = {
  schema_version: z.literal("2.0"),
  data_version: z.string(),
  anchor_date: day,
};

export const metaSchema = z.object({
  ...version,
  updated_at_cst: z.string(),
  active_event_count: z.int(),
  pipeline_status: z.enum(["healthy", "degraded_ingest", "degraded_llm", "simulation"]),
  degraded_notice: z.nullable(z.string()),
});

const link = z.string().check(z.regex(/^https?:\/\//));
const source = z.object({ media: z.string(), url: link, published_at: day });

const brief = {
  title: z.string(),
  origin_adcode: adcode,
  origin_city: z.string(),
  supply_chain_level: z.enum(["L1", "L2", "L3", "L4"]),
  hazard_severity: z.int().check(z.gte(1), z.lte(5)),
  incident_date: day,
  seizure_date: z.nullable(day),
  is_seized: z.boolean(),
  media_resonance: z.object({
    article_count: z.int(),
    weighted_score: z.number(),
    top_sources: z.array(source),
  }),
  plain_summary: z.string(),
};

const exposure = z.object({
  relation,
  path_cities: z.array(z.string()).check(z.minLength(1)),
  estimated_transit_days: z.number(),
  transfer_weight: unit,
  control_date: z.nullable(day),
  release: z.nullable(z.object({ first: day, last: day })),
  processing_stage: z.int().check(z.gte(0)),
});

const series = z.object({
  today_score: score,
  trend_7d: z.enum(["rising", "stable", "falling"]),
  scores,
  point_explanations: z.record(
    z.string(),
    z.array(
      z.object({
        event_id: z.string(),
        contribution_score: score,
        share_pct: score,
        mostly_residual: z.boolean(),
        reason: z.string(),
      }),
    ),
  ),
});

export const citySchema = z.object({
  ...version,
  adcode,
  city_name: z.string(),
  province_name: z.string(),
  dates,
  today_index: z.literal(TODAY),
  daily_advice: z.object({
    overall_level: band,
    headline: z.string(),
    avoid_foods: z.array(food),
    caution_foods: z.array(food),
    low_signal_foods: z.array(food),
  }),
  events: z.record(
    z.string(),
    z.object({
      ...brief,
      propagation_by_food: z.record(food, exposure),
    }),
  ),
  series: z.record(food, series),
});

export const timelineSchema = z.object({
  ...version,
  dates,
  scores: z.record(food, z.record(adcode, scores)),
});

export const eventsSchema = z.object({
  ...version,
  events: z.array(
    z.object({
      ...brief,
      event_id: z.string(),
      foods: z.array(food),
      is_contained: z.boolean(),
      reach: z.array(
        z.object({
          adcode,
          peak_score: score,
          relation,
          estimated_transit_days: z.number(),
        }),
      ),
    }),
  ),
});

const text = z.string().check(z.minLength(1));

export const healthTipSchema = z.object({
  ...version,
  tip: z.nullable(
    z.object({
      title: text,
      misconception: text,
      fact: text,
      action: text,
      evidence: z.object({
        pmid: z.string().check(z.regex(/^[1-9]\d{0,8}$/)),
        title: text,
        journal: text,
        year: z.int(),
      }),
    }),
  ),
});

export type Band = z.infer<typeof band>;
export type Meta = z.infer<typeof metaSchema>;
export type CityRisk = z.infer<typeof citySchema>;
export type Series = z.infer<typeof series>;
export type Exposure = z.infer<typeof exposure>;
export type Trace = CityRisk["events"][string];
export type Timeline = z.infer<typeof timelineSchema>;
export const boardSchema = z.object({
  ...version,
  notices: z.array(
    z.object({
      title: z.string(),
      issuer: z.string(),
      is_dated: z.boolean(),
      summary: z.string(),
      advice: z.string(),
      source,
      findings: z.array(
        z.object({
          company: z.string(),
          food: z.nullable(z.string()),
          problem: z.nullable(z.string()),
        }),
      ),
    }),
  ),
  companies: z.array(
    z.object({
      name: z.string(),
      adcode: z.nullable(z.string()),
      mentions: z
        .array(z.object({ title: z.string(), is_dated: z.boolean(), source }))
        .check(z.minLength(1)),
      foods: z.array(z.string()),
      failures: z.array(
        z.object({ food: z.string(), problem: z.nullable(z.string()), url: link }),
      ),
      products: z.array(z.string()),
      products_url: z.nullable(link),
    }),
  ),
});

export type Board = z.infer<typeof boardSchema>;
export type Company = Board["companies"][number];
export type Notice = Board["notices"][number];
export type NationalEvent = z.infer<typeof eventsSchema>["events"][number];
export type EventBrief = Pick<NationalEvent, keyof NationalEvent & keyof Trace>;
