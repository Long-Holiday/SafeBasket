import { NATION } from "@/shared/geo/places";
import { monthDay } from "@/shared/lib/date";
import type { Band, EventBrief, Exposure, NationalEvent } from "./risk";

export const BANDS: Record<Band, { floor: number; label: string; meaning: string }> = {
  low: { floor: 0, label: "平稳", meaning: "已收录报道里没有明显风险信号，照常挑选、照常清洗煮熟。" },
  medium: { floor: 30, label: "留心", meaning: "附近有相关事件，买之前先问产地和检疫票据。" },
  high: { floor: 60, label: "暂避", meaning: "风险信号偏强，这几天先换别的食材。" },
};

export const bandOf = (score: number): Band =>
  score >= BANDS.high.floor ? "high" : score >= BANDS.medium.floor ? "medium" : "low";

export const SUPPLY_LEVELS: Record<EventBrief["supply_chain_level"], string> = {
  L1: "零售摊点",
  L2: "本地批发或连锁",
  L3: "大型冷库、屠宰场或一级批发",
  L4: "主产区大范围",
};

export const RESIDUAL = "这部分分数主要来自事件的残余影响，不代表涉事批次仍在售。";

const UNCONTROLLED = "尚未见查封或召回报道";
const controlled = (date: string | null) =>
  `${date ? monthDay(date) : ""}有查封或召回报道，不代表外销批次已全部追回`;

export const originControl = ({ is_seized, seizure_date }: EventBrief): string =>
  is_seized ? controlled(seizure_date) : UNCONTROLLED;

export function localControl({ is_seized }: EventBrief, { relation, control_date }: Exposure): string {
  if (!control_date) return is_seized ? "产地有查封或召回报道，尚未见本地处置报道" : UNCONTROLLED;
  return relation === "explicit_destination"
    ? `${monthDay(control_date)}有本地处置报道`
    : controlled(control_date);
}

function shipment({ release }: Exposure): string {
  if (!release) return "";
  const { first, last } = release;
  return `，${monthDay(first)}${first === last ? "" : `至${monthDay(last)}`}出货`;
}

export function arrival(exposure: Exposure, food: string): string {
  const { relation, path_cities, estimated_transit_days, processing_stage } = exposure;
  const shipped = shipment(exposure);
  if (relation === "local") {
    return `${processing_stage ? `涉事原料在本地加工成${food}` : "事件就发生在本地"}${shipped}。`;
  }
  if (relation === "inferred" && !processing_stage && path_cities[0] === NATION.name) {
    return "该事件影响范围为全国，尚未确认本地具体流通批次。";
  }
  const source = processing_stage ? `涉事原料在${path_cities[0]}加工成${food}${shipped}。` : "";
  const basis =
    relation === "explicit_destination"
      ? "报道点名流向本地"
      : "报道没有点名本地，按物流网络推算可能波及";
  return `${source}${basis}${source ? "" : shipped}，运输约 ${estimated_transit_days.toFixed(1)} 天（估算）。`;
}

export function reachNote(
  { origin_adcode }: NationalEvent,
  { adcode, relation }: NationalEvent["reach"][number],
): string {
  if (relation === "local") return adcode === origin_adcode ? "事发地" : "加工地";
  if (origin_adcode === NATION.adcode && relation === "inferred") return "全国范围";
  return relation === "explicit_destination" ? "报道点名" : "模型推算";
}
