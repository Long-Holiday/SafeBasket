import type { ReactNode } from "react";
import type { CityRisk } from "@/shared/contract/risk";
import { monthDay, weekday } from "@/shared/lib/date";
import styles from "./TodayHero.module.css";
import { outlook, verdict } from "./verdict";

interface Props {
  risk: CityRisk;
  notice: string | null;
  actions: ReactNode;
  children: ReactNode;
}

export function TodayHero({ risk, notice, actions, children }: Props) {
  const { daily_advice: advice, anchor_date } = risk;
  const trend = outlook(risk.series, risk.dates);
  const detail = advice.headline === notice ? null : advice.headline;
  return (
    <section className={styles.hero} data-band={advice.overall_level} aria-label="今日买菜建议">
      <div className={styles.inner}>
        <div className={styles.actions}>{actions}</div>
        <p className={styles.date}>
          {monthDay(anchor_date)} {weekday(anchor_date)}
        </p>
        <h1>
          {verdict(advice).map((phrase) => (
            <span key={phrase}>{phrase}</span>
          ))}
        </h1>
        <p className={styles.support}>
          {trend && <strong>{trend}。</strong>}
          {detail}
        </p>
        {children}
      </div>
    </section>
  );
}
