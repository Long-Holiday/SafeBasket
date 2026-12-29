import { type CityRisk, FOODS, type Food, TODAY } from "@/shared/contract/risk";
import { bandOf, FOOD_NAMES } from "@/shared/contract/wording";
import { BandBadge } from "@/shared/ui/BandBadge";
import { FoodIcon } from "@/shared/ui/FoodIcon";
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
  series: CityRisk["series"];
  selected: Food;
  onSelect: (food: Food) => void;
}

export const FoodCards = ({ series, selected, onSelect }: Props) => (
  <ul className={styles.cards}>
    {FOODS.map((food) => {
      const { scores, today_score } = series[food];
      return (
        <li key={food}>
          <button
            type="button"
            className={styles.card}
            aria-pressed={food === selected}
            onClick={() => onSelect(food)}
          >
            <span className={styles.name}>
              <FoodIcon food={food} />
              {FOOD_NAMES[food]}
            </span>
            <span className={styles.score}>{today_score}</span>
            <BandBadge band={bandOf(today_score)} />
            <DailyBars scores={scores} />
          </button>
        </li>
      );
    })}
  </ul>
);
