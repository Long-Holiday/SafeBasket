import { type CityRisk, type Series, TODAY, type Trace } from "@/shared/contract/risk";
import { nickname } from "@/shared/geo/cities";
import { monthDay } from "@/shared/lib/date";
import { EventFacts } from "@/shared/ui/EventFacts";
import styles from "./Causes.module.css";

function Route({ trace, food }: { trace: Trace; food: string }) {
  const { relation, path_cities, estimated_transit_days } =
    trace.propagation_by_food[food] ?? trace.propagation;
  if (relation === "local") return <p className={styles.basis}>事件就发生在本地。</p>;
  return (
    <div>
      <ol className={styles.route}>
        {path_cities.map((city, index) => (
          <li key={`${city}-${index}`}>
            <span>{nickname(city)}</span>
          </li>
        ))}
      </ol>
      <p className={styles.basis}>
        {relation === "explicit_destination"
          ? "报道点名流向本地"
          : "报道没有点名本地，按物流网络推算可能波及"}
        ，运输约 {estimated_transit_days.toFixed(1)} 天（估算）。
      </p>
    </div>
  );
}

interface Props {
  risk: CityRisk;
  food: string;
  series: Series;
  day: number;
}

export function Causes({ risk, food, series, day }: Props) {
  const shares = new Map(
    series.point_explanations[day]?.map((item) => [item.event_id, item.share_pct] as const),
  );
  const related = Object.entries(risk.events)
    .filter(([, trace]) => trace.propagation_by_food[food])
    .sort(([a], [b]) => (shares.get(b) ?? 0) - (shares.get(a) ?? 0));
  const when = day === TODAY ? "今天" : monthDay(risk.dates[day] ?? "");

  return (
    <section className={styles.causes} aria-labelledby="causes-title">
      <h2 id="causes-title">为什么是这个分数</h2>
      {!related.length ? (
        <p>
          已收录的事件对本地{food}影响很小，不逐一列出。没有报道不等于检测合格，买菜时照常看产地和检疫标识。
        </p>
      ) : (
        related.map(([id, trace], index) => (
          <details key={id} open={index === 0}>
            <summary>
              <span>
                {trace.title}
                {shares.has(id) && (
                  <small>
                    占{when}分数的 {shares.get(id)}%
                  </small>
                )}
              </span>
            </summary>
            <div className={styles.body}>
              <Route trace={trace} food={food} />
              <EventFacts event={trace} />
            </div>
          </details>
        ))
      )}
    </section>
  );
}
