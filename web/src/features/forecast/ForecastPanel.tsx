import { useState } from "react";
import { type CityRisk, type Series, TODAY } from "@/shared/contract/risk";
import { Causes } from "./Causes";
import styles from "./ForecastPanel.module.css";
import { TrendSection } from "./TrendSection";

const TRENDS: Record<Series["trend_7d"], string> = {
  rising: "未来一周走高",
  stable: "未来一周变化不大",
  falling: "未来一周走低",
};
const percent = (value: number) => `${(value * 100).toFixed(1)}%`;

interface Props {
  risk: CityRisk;
  food: string;
  series: Series;
}

export function ForecastPanel({ risk, food, series }: Props) {
  const [day, setDay] = useState(TODAY);
  const { calibrated_fail_prob: probability, baseline_fail_prob: usual, fail_prob_ci90: range } = series;

  return (
    <div className={styles.panel}>
      <TrendSection
        food={food}
        caption={TRENDS[series.trend_7d]}
        dates={risk.dates}
        series={risk.series}
        day={day}
        onDay={setDay}
      >
        {probability !== null && usual !== null && range && (
          <p className={styles.note}>
            另按历史抽检估计，今天本地同类储运食品抽检不合格率约 {percent(probability)}（区间{" "}
            {percent(range[0])} 到 {percent(range[1])}），平时约 {percent(usual)}，与上方风险指数不是同一指标。
          </p>
        )}
      </TrendSection>
      <Causes risk={risk} food={food} series={series} day={day} />
    </div>
  );
}
