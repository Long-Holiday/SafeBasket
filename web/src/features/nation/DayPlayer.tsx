import { useEffect, useState } from "react";
import { DAYS, TODAY } from "@/shared/contract/risk";
import { monthDay } from "@/shared/lib/date";
import styles from "./DayPlayer.module.css";

const FRAME_MS = 420;
const LAST = DAYS - 1;

interface Props {
  dates: string[];
  day: number;
  onDay: (day: number) => void;
}

export function DayPlayer({ dates, day, onDay }: Props) {
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    if (!playing) return;
    const timer = setTimeout(() => {
      onDay(day + 1);
      if (day + 1 >= LAST) setPlaying(false);
    }, FRAME_MS);
    return () => clearTimeout(timer);
  }, [playing, day, onDay]);

  const toggle = () => {
    if (!playing && day === LAST) onDay(0);
    setPlaying(!playing);
  };
  const label = day === TODAY ? "今天" : `${monthDay(dates[day] ?? "")}${day > TODAY ? "（估算）" : ""}`;

  return (
    <div className={styles.player}>
      <button type="button" onClick={toggle}>
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <path d={playing ? "M5 3h3.5v14H5zM11.5 3H15v14h-3.5z" : "M5 2.5v15l12-7.5z"} />
        </svg>
        {playing ? "暂停" : "播放变化"}
      </button>
      <div className={styles.track}>
        <output>{label}</output>
        <input
          type="range"
          min={0}
          max={LAST}
          value={day}
          aria-label="地图日期"
          aria-valuetext={label}
          style={{ backgroundSize: `${(day / LAST) * 100}% 100%` }}
          onChange={(event) => {
            setPlaying(false);
            onDay(event.target.valueAsNumber);
          }}
        />
      </div>
    </div>
  );
}
