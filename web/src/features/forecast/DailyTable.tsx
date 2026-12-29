import { type CityRisk, FOODS, TODAY } from "@/shared/contract/risk";
import { bandOf, FOOD_NAMES } from "@/shared/contract/wording";
import { monthDay } from "@/shared/lib/date";
import styles from "./DailyTable.module.css";

export const DailyTable = ({ dates, series }: Pick<CityRisk, "dates" | "series">) => (
  <details className={styles.table}>
    <summary>查看五类食材的每日分数</summary>
    <div className={styles.scroll} tabIndex={0} role="region" aria-label="每日分数表">
      <table>
        <thead>
          <tr>
            <th scope="col">日期</th>
            {FOODS.map((food) => (
              <th key={food} scope="col">
                {FOOD_NAMES[food]}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {dates.map((date, index) => (
            <tr key={date} data-today={index === TODAY || undefined}>
              <th scope="row">{index === TODAY ? "今天" : monthDay(date)}</th>
              {FOODS.map((food) => {
                const score = series[food].scores[index] ?? 0;
                return (
                  <td key={food} data-band={bandOf(score)}>
                    {score}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  </details>
);
