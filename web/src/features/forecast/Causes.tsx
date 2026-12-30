import { type CityRisk, type Exposure, type Series, TODAY } from "@/shared/contract/risk";
import { arrival, localControl, RESIDUAL } from "@/shared/contract/wording";
import { nickname } from "@/shared/geo/cities";
import { monthDay } from "@/shared/lib/date";
import { EventFacts } from "@/shared/ui/EventFacts";
import styles from "./Causes.module.css";

function Route({ exposure, food }: { exposure: Exposure; food: string }) {
  return (
    <div>
      {exposure.relation !== "local" && (
        <ol className={styles.route}>
          {exposure.path_cities.map((city, index) => (
            <li key={`${city}-${index}`}>
              <span>{nickname(city)}</span>
            </li>
          ))}
        </ol>
      )}
      <p className={styles.basis}>{arrival(exposure, food)}</p>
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
  const points = new Map(series.point_explanations[day]?.map((item) => [item.event_id, item] as const));
  const share = (id: string) => points.get(id)?.share_pct ?? 0;
  const related = Object.entries(risk.events)
    .flatMap(([id, trace]) => {
      const exposure = trace.propagation_by_food[food];
      return exposure ? [{ id, trace, exposure }] : [];
    })
    .sort(({ id: a }, { id: b }) => share(b) - share(a));
  const when = day === TODAY ? "今天" : monthDay(risk.dates[day] ?? "");

  return (
    <section className={styles.causes} aria-labelledby="causes-title">
      <h2 id="causes-title">为什么是这个分数</h2>
      {!related.length ? (
        <p>
          已收录的事件对本地{food}影响很小，不逐一列出。没有报道不等于检测合格，买菜时照常看产地和检疫标识。
        </p>
      ) : (
        related.map(({ id, trace, exposure }, index) => (
          <details key={id} open={index === 0}>
            <summary>
              <span>
                {trace.title}
                {points.has(id) && (
                  <small>
                    占{when}分数的 {share(id)}%
                  </small>
                )}
              </span>
            </summary>
            <div className={styles.body}>
              <Route exposure={exposure} food={food} />
              {points.get(id)?.mostly_residual && <p className={styles.basis}>{RESIDUAL}</p>}
              <EventFacts event={trace} control={localControl(trace, exposure)} />
            </div>
          </details>
        ))
      )}
    </section>
  );
}
