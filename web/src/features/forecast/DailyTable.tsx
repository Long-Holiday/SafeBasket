import { TODAY } from "@/shared/contract/risk";
import { bandOf } from "@/shared/contract/wording";
import { monthDay } from "@/shared/lib/date";
import styles from "./DailyTable.module.css";

interface Props {
  dates: string[];
  series: Record<string, { scores: number[] }>;
}

export const DailyTable = ({ dates, series }: Props) => (
  <details className={styles.table}>
    <summary>查看各食材的每日分数</summary>
    <div className={styles.scroll} tabIndex={0} role="region" aria-label="每日分数表">
      <table>
        <thead>
          <tr>
            <th scope="col">日期</th>
            {Object.keys(series).map((food) => (
              <th key={food} scope="col">
                {food}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {dates.map((date, index) => (
            <tr key={date} data-today={index === TODAY || undefined}>
              <th scope="row">{index === TODAY ? "今天" : monthDay(date)}</th>
              {Object.entries(series).map(([food, { scores }]) => {
                const score = scores[index] ?? 0;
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
