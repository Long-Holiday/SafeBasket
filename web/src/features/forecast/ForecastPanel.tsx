import { useState } from "react";
import { type CityRisk, type Series, TODAY } from "@/shared/contract/risk";
import { bandOf } from "@/shared/contract/wording";
import { monthDay, weekday } from "@/shared/lib/date";
import { BandBadge } from "@/shared/ui/BandBadge";
import { Causes } from "./Causes";
import { DailyTable } from "./DailyTable";
import styles from "./ForecastPanel.module.css";
import { TrendChart } from "./TrendChart";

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
  const score = series.scores[day] ?? 0;
  const date = risk.dates[day] ?? risk.anchor_date;
  const { calibrated_fail_prob: probability, baseline_fail_prob: usual, fail_prob_ci90: range } = series;

  return (
    <div className={styles.panel}>
      <section className={styles.trend} aria-label={`${food}风险走势`}>
        <header className={styles.readout}>
          <h2>{food}</h2>
          <p>{TRENDS[series.trend_7d]}</p>
          <p className={styles.date}>
            {day === TODAY ? "今天" : monthDay(date)} {weekday(date)}
          </p>
          <p className={styles.value}>
            <strong>{score}</strong>
            <BandBadge band={bandOf(score)} />
          </p>
        </header>
        <TrendChart
          name={food}
          dates={risk.dates}
          scores={series.scores}
          day={day}
          onDay={setDay}
        />
        {probability !== null && usual !== null && range && (
          <p className={styles.note}>
            另按历史抽检估计，今天本地同类储运食品抽检不合格率约 {percent(probability)}（区间{" "}
            {percent(range[0])} 到 {percent(range[1])}），平时约 {percent(usual)}，与上方风险指数不是同一指标。
          </p>
        )}
        <DailyTable dates={risk.dates} series={risk.series} />
      </section>
      <Causes risk={risk} food={food} series={series} day={day} />
    </div>
  );
}
