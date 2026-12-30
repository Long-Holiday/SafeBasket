import type { ReactNode } from "react";
import type { EventBrief } from "@/shared/contract/risk";
import { SUPPLY_LEVELS } from "@/shared/contract/wording";
import { monthDay } from "@/shared/lib/date";
import styles from "./EventFacts.module.css";

const seizure = ({ is_seized, seizure_date }: EventBrief) =>
  is_seized
    ? `${seizure_date ? monthDay(seizure_date) : ""}有查封或召回报道，不代表外销批次已全部追回`
    : "尚未见查封或召回报道";

export const EventFacts = ({ event, children }: { event: EventBrief; children?: ReactNode }) => (
  <>
    <p className={styles.summary}>{event.plain_summary}</p>
    {children}
    <dl className={styles.facts}>
      <div>
        <dt>案发</dt>
        <dd>{monthDay(event.incident_date)}</dd>
      </div>
      <div>
        <dt>处置</dt>
        <dd>{seizure(event)}</dd>
      </div>
      <div>
        <dt>环节</dt>
        <dd>{SUPPLY_LEVELS[event.supply_chain_level]}</dd>
      </div>
      <div>
        <dt>危害程度</dt>
        <dd>{event.hazard_severity} 级（最高 5 级）</dd>
      </div>
    </dl>
    <p className={styles.sources}>{event.media_resonance.article_count} 篇报道，点开看原文</p>
    <ul className={styles.links}>
      {event.media_resonance.top_sources.map((source) => (
        <li key={source.url}>
          <a href={source.url} target="_blank" rel="noreferrer">
            {source.media}
            <span>{monthDay(source.published_at)}</span>
          </a>
        </li>
      ))}
    </ul>
  </>
);
