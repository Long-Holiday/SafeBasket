import type { Band, EventBrief, Food } from "./risk";

export const FOOD_NAMES: Record<Food, string> = {
  fresh_pork: "鲜猪肉",
  frozen_pork: "冻猪肉",
  leafy_veg: "叶菜",
  storable_produce: "耐储果蔬",
  aquatic: "水产",
};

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
