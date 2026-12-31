import { cityOf } from "@/shared/geo/cities";
import styles from "./CityRanking.module.css";

interface Props {
  rows: { adcode: string; score: number; note: string }[];
  limit?: number;
  onPick: (adcode: string) => void;
}

export const CityRanking = ({ rows, limit = 8, onPick }: Props) => (
  <ol className={styles.ranking}>
    {rows.slice(0, limit).map(({ adcode, score, note }) => (
      <li key={adcode}>
        <button type="button" onClick={() => onPick(adcode)}>
          <span>{cityOf(adcode).name}</span>
          <small>{note}</small>
          <strong>{score}</strong>
        </button>
      </li>
    ))}
  </ol>
);
