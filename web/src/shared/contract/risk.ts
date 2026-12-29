import * as z from "zod/mini";

export const DAYS = 29;
export const TODAY = 14;
export const FOODS = [
  "fresh_pork",
  "frozen_pork",
  "leafy_veg",
  "storable_produce",
  "aquatic",
] as const;

const score = z.int().check(z.gte(0), z.lte(100));
const scores = z.array(score).check(z.length(DAYS));
const day = z.iso.date();
const dates = z.array(day).check(z.length(DAYS));
const adcode = z.string().check(z.regex(/^[1-9]\d{5}$/));
const unit = z.number().check(z.gte(0), z.lte(1));
const food = z.enum(FOODS);
const band = z.enum(["low", "medium", "high"]);
const relation = z.enum(["local", "explicit_destination", "inferred"]);
const version = {
  schema_version: z.literal("1.0"),
  data_version: z.string(),
  anchor_date: day,
};

export const metaSchema = z.object({
  ...version,
  updated_at_cst: z.string(),
  active_event_count: z.int(),
  pipeline_status: z.enum(["healthy", "degraded_ingest", "degraded_llm", "simulation"]),
  degraded_notice: z.nullable(z.string()),
  calibration_status: z.enum(["uncalibrated", "calibrated"]),
});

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
    top_sources: z.array(
      z.object({
        media: z.string(),
        url: z.string().check(z.regex(/^https?:\/\//)),
        published_at: day,
      }),
    ),
  }),
  plain_summary: z.string(),
};

const propagation = z.object({
  relation,
  path_cities: z.array(z.string()).check(z.minLength(1)),
  estimated_transit_days: z.number(),
  transfer_weight: unit,
});

const series = z.object({
  label: z.string(),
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
        reason: z.string(),
      }),
    ),
  ),
  calibrated_fail_prob: z.nullable(unit),
  baseline_fail_prob: z.nullable(unit),
  fail_prob_ci90: z.nullable(z.tuple([unit, unit])),
  risk_ratio: z.nullable(z.number()),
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
    avoid_categories: z.array(food),
    caution_categories: z.array(food),
    safe_categories: z.array(food),
  }),
  events: z.record(
    z.string(),
    z.object({
      ...brief,
      propagation,
      propagation_by_category: z.partialRecord(food, propagation),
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
      food_categories: z.array(food),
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

export type Food = z.infer<typeof food>;
export type Band = z.infer<typeof band>;
export type Relation = z.infer<typeof relation>;
export type Meta = z.infer<typeof metaSchema>;
export type CityRisk = z.infer<typeof citySchema>;
export type Series = z.infer<typeof series>;
export type Trace = CityRisk["events"][string];
export type Timeline = z.infer<typeof timelineSchema>;
export type NationalEvent = z.infer<typeof eventsSchema>["events"][number];
export type EventBrief = Pick<NationalEvent, keyof NationalEvent & keyof Trace>;
