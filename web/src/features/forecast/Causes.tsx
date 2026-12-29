import { type CityRisk, type Food, TODAY, type Trace } from "@/shared/contract/risk";
import { FOOD_NAMES } from "@/shared/contract/wording";
import { nickname } from "@/shared/geo/cities";
import { monthDay } from "@/shared/lib/date";
import { EventFacts } from "@/shared/ui/EventFacts";
import styles from "./Causes.module.css";

function Route({ trace, food }: { trace: Trace; food: Food }) {
  const { relation, path_cities, estimated_transit_days } =
    trace.propagation_by_category[food] ?? trace.propagation;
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

export function Causes({ risk, food, day }: { risk: CityRisk; food: Food; day: number }) {
  const { scores, point_explanations } = risk.series[food];
  const shares = new Map(
    point_explanations[day]?.map((item) => [item.event_id, item.share_pct] as const),
  );
  const related = Object.entries(risk.events)
    .filter(([, trace]) => trace.propagation_by_category[food])
    .sort(([a], [b]) => (shares.get(b) ?? 0) - (shares.get(a) ?? 0));
  const when = day === TODAY ? "今天" : monthDay(risk.dates[day] ?? "");
  const quiet = scores.every((score) => score === 0);

  return (
    <section className={styles.causes} aria-labelledby="causes-title">
      <h2 id="causes-title">为什么是这个分数</h2>
      {quiet || !related.length ? (
        <p>
          这 29 天里，没有已收录的事件影响本地{FOOD_NAMES[food]}
          。没有报道不等于检测合格，买菜时照常看产地和检疫标识。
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
