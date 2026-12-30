import type { ReactNode } from "react";
import { TODAY } from "@/shared/contract/risk";
import { bandOf } from "@/shared/contract/wording";
import { monthDay, weekday } from "@/shared/lib/date";
import { BandBadge } from "@/shared/ui/BandBadge";
import { DailyTable } from "./DailyTable";
import styles from "./ForecastPanel.module.css";
import { TrendChart } from "./TrendChart";

interface Props {
  food: string;
  caption: string;
  dates: string[];
  series: Record<string, { scores: number[] }>;
  day: number;
  onDay: (day: number) => void;
  children?: ReactNode;
}

export function TrendSection({ food, caption, dates, series, day, onDay, children }: Props) {
  const scores = series[food]?.scores ?? [];
  const score = scores[day] ?? 0;
  const date = dates[day] ?? "";
  return (
    <section aria-label={`${food}风险走势`}>
      <header className={styles.readout}>
        <h2>{food}</h2>
        <p>{caption}</p>
        <p className={styles.date}>
          {day === TODAY ? "今天" : monthDay(date)} {weekday(date)}
        </p>
        <p className={styles.value}>
          <strong>{score}</strong>
          <BandBadge band={bandOf(score)} />
        </p>
      </header>
      <TrendChart name={food} dates={dates} scores={scores} day={day} onDay={onDay} />
      {children}
      <DailyTable dates={dates} series={series} />
    </section>
  );
}
