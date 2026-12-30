import type { ReactNode } from "react";
import { monthDay, weekday } from "@/shared/lib/date";
import styles from "./TodayHero.module.css";
import type { Brief } from "./brief";
import { outlook } from "./verdict";

interface Props {
  brief: Brief;
  risk: { anchor_date: string; dates: string[]; series: Record<string, { scores: number[] }> };
  notice: string | null;
  actions: ReactNode;
  children: ReactNode;
}

export function TodayHero({ brief, risk, notice, actions, children }: Props) {
  const { anchor_date } = risk;
  const trend = outlook(risk.series, risk.dates);
  const detail = brief.detail === notice ? null : brief.detail;
  return (
    <section className={styles.hero} data-band={brief.level} aria-label="今日买菜建议">
      <div className={styles.inner}>
        <div className={styles.actions}>{actions}</div>
        <p className={styles.date}>
          {monthDay(anchor_date)} {weekday(anchor_date)}
        </p>
        <h1>
          {brief.phrases.map((phrase) => (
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
