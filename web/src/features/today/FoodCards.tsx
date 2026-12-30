import { useState } from "react";
import { TODAY } from "@/shared/contract/risk";
import { bandOf } from "@/shared/contract/wording";
import { BandBadge } from "@/shared/ui/BandBadge";
import styles from "./FoodCards.module.css";

const PLOT = 40;

const DailyBars = ({ scores }: { scores: number[] }) => (
  <svg className={styles.bars} viewBox={`0 0 ${scores.length * 6} ${PLOT}`} preserveAspectRatio="none" aria-hidden="true">
    {scores.map((score, index) => {
      const height = Math.max(1.5, (score / 100) * PLOT);
      return (
        <rect
          key={index}
          x={index * 6 + 0.75}
          y={PLOT - height}
          width={4.5}
          height={height}
          data-band={bandOf(score)}
          data-when={index === TODAY ? "today" : index < TODAY ? "past" : "future"}
        />
      );
    })}
  </svg>
);

interface Props {
  series: Record<string, { scores: number[]; today_score: number }>;
  limit?: number;
  selected: string | undefined;
  onSelect: (food: string) => void;
}

export function FoodCards({ series, limit = Infinity, selected, onSelect }: Props) {
  const [expanded, setExpanded] = useState(false);
  const foods = Object.entries(series);
  if (!foods.length) {
    return (
      <p className={styles.quiet}>
        这 29 天里，没有已收录的事件影响本地食材。没有报道不等于检测合格，买菜时照常看产地和检疫标识。
      </p>
    );
  }
  return (
    <ul className={styles.cards}>
      {(expanded ? foods : foods.slice(0, limit)).map(([food, { scores, today_score }]) => (
        <li key={food}>
          <button
            type="button"
            className={styles.card}
            aria-pressed={food === selected}
            onClick={() => onSelect(food)}
          >
            <span className={styles.name}>{food}</span>
            <span className={styles.score}>{today_score}</span>
            <BandBadge band={bandOf(today_score)} />
            <DailyBars scores={scores} />
          </button>
        </li>
      ))}
      {!expanded && foods.length > limit && (
        <li>
          <button type="button" className={styles.more} onClick={() => setExpanded(true)}>
            展开其余 {foods.length - limit} 种
          </button>
        </li>
      )}
    </ul>
  );
}
