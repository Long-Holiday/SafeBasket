import type { Meta } from "@/shared/contract/risk";
import { chinaToday, daysBetween, monthDay } from "@/shared/lib/date";

const FALLBACK = "部分新闻源暂时没更新，曲线按已有事件推算。";

export function notices(meta: Meta, now: Date, offline: boolean): string[] {
  const age = daysBetween(meta.anchor_date, chinaToday(now));
  return [
    meta.pipeline_status !== "healthy" && (meta.degraded_notice ?? FALLBACK),
    age > 0 && `数据停在${monthDay(meta.anchor_date)}，已有 ${age} 天没更新，请以当地监管通报为准。`,
    offline && "现在连不上网络，显示的是上次打开时的数据。",
  ].filter((text) => text !== false);
}
