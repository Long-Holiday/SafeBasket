import { useState } from "react";
import { ranking } from "@/shared/contract/curves";
import type { RegionRisk } from "@/shared/contract/region";
import { TODAY } from "@/shared/contract/risk";
import { originControl } from "@/shared/contract/wording";
import { cityOf } from "@/shared/geo/cities";
import { monthDay } from "@/shared/lib/date";
import { CityRanking } from "@/shared/ui/CityRanking";
import { EventFacts } from "@/shared/ui/EventFacts";
import causes from "./Causes.module.css";
import styles from "./ForecastPanel.module.css";
import { TrendSection } from "./TrendSection";

interface Props {
  risk: RegionRisk;
  food: string;
  onCity: (adcode: string) => void;
}

export function RegionPanel({ risk, food, onCity }: Props) {
  const [day, setDay] = useState(TODAY);
  const cities = ranking(risk.series[food]?.cities ?? new Map(), day);
  const events = risk.events.filter(({ foods }) => foods.includes(food));
  const when = day === TODAY ? "今天" : monthDay(risk.dates[day] ?? "");

  return (
    <div className={styles.panel}>
      <TrendSection
        food={food}
        caption="每天取各城市中的最高分"
        dates={risk.dates}
        series={risk.series}
        day={day}
        onDay={setDay}
      />
      <div className={styles.aside}>
        <section className={causes.causes} aria-labelledby="cities-title">
          <h2 id="cities-title">
            {when}
            {food}分数最高的城市
          </h2>
          {cities.length ? (
            <>
              <CityRanking
                rows={cities.map((item) => ({ ...item, note: cityOf(item.adcode).province }))}
                onPick={onCity}
              />
              <p className={styles.note}>共 {cities.length} 城有分数，点城市看当地的买菜建议和原因。</p>
            </>
          ) : (
            <p>{when}各城市都没有风险信号。没有报道不等于检测合格。</p>
          )}
        </section>
        {events.length > 0 && (
          <section className={causes.causes} aria-labelledby="events-title">
            <h2 id="events-title">
              涉及{food}的事件（{events.length}）
            </h2>
            {events.map((event) => (
              <details key={event.event_id}>
                <summary>{event.title}</summary>
                <div className={causes.body}>
                  <EventFacts event={event} control={originControl(event)} />
                </div>
              </details>
            ))}
          </section>
        )}
      </div>
    </div>
  );
}
