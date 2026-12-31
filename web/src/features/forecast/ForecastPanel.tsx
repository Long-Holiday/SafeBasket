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

interface Props {
  risk: CityRisk;
  food: string;
  series: Series;
}

export function ForecastPanel({ risk, food, series }: Props) {
  const [day, setDay] = useState(TODAY);

  return (
    <div className={styles.panel}>
      <TrendSection
        food={food}
        caption={TRENDS[series.trend_7d]}
        dates={risk.dates}
        series={risk.series}
        day={day}
        onDay={setDay}
      />
      <Causes risk={risk} food={food} series={series} day={day} />
    </div>
  );
}
