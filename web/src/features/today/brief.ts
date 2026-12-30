import { ranking } from "@/shared/contract/curves";
import type { RegionRisk } from "@/shared/contract/region";
import { type Band, type CityRisk, TODAY } from "@/shared/contract/risk";
import { cityOf } from "@/shared/geo/cities";
import { QUIET, verdict } from "./verdict";

export interface Brief {
  level: Band;
  phrases: string[];
  detail: string;
}

export const cityBrief = ({ daily_advice: advice }: CityRisk): Brief => ({
  level: advice.overall_level,
  phrases: verdict(advice),
  detail: advice.headline,
});

export function regionBrief({ levels, series }: RegionRisk): Brief {
  const phrases = [
    levels.high && `${levels.high} 城有食材先别买`,
    levels.medium && `${levels.medium} 城有食材要留心`,
  ].filter((phrase) => phrase !== 0);
  const [food, top] = Object.entries(series)[0] ?? [];
  const [lead] = top ? ranking(top.cities, TODAY) : [];
  return {
    level: levels.high ? "high" : levels.medium ? "medium" : "low",
    phrases: phrases.length ? phrases.map((text, i) => (i < phrases.length - 1 ? `${text}，` : text)) : QUIET,
    detail: lead
      ? `今天分数最高的是${cityOf(lead.adcode).name}的${food}，${lead.score} 分。下面每种食材取各城市中的最高分，不代表每座城市都有风险。`
      : "已收录报道未显示明显风险信号，不代表食品绝对安全。请留意当地监管通报。",
  };
}
