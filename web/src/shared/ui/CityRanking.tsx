import { cityOf } from "@/shared/geo/cities";
import styles from "./CityRanking.module.css";

const LISTED = 8;

interface Props {
  rows: { adcode: string; score: number; note: string }[];
  onPick: (adcode: string) => void;
}

export const CityRanking = ({ rows, onPick }: Props) => (
  <ol className={styles.ranking}>
    {rows.slice(0, LISTED).map(({ adcode, score, note }) => (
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
