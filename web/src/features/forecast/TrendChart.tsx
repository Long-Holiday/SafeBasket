import type { KeyboardEvent, PointerEvent } from "react";
import { DAYS, TODAY } from "@/shared/contract/risk";
import { BANDS, bandOf } from "@/shared/contract/wording";
import { monthDay } from "@/shared/lib/date";
import { useSize } from "@/shared/lib/useSize";
import { type Point, smoothPath } from "./curve";
import styles from "./TrendChart.module.css";

const LAST = DAYS - 1;
const STEPS: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, PageDown: -7, PageUp: 7 };
const clampDay = (day: number) => Math.min(LAST, Math.max(0, day));

interface Props {
  name: string;
  dates: string[];
  scores: number[];
  day: number;
  onDay: (day: number) => void;
}

export function TrendChart({ name, dates, scores, day, onDay }: Props) {
  const [frame, { width, height, rem }] = useSize<HTMLDivElement>();
  const inset = 0.6 * rem;
  const top = 2.2 * rem;
  const floor = Math.max(top, height - 2.2 * rem);
  const x = (index: number) => inset + (index / LAST) * (width - 2 * inset);
  const y = (score: number) => floor - (score / 100) * (floor - top);
  const points = scores.map((score, index): Point => [x(index), y(score)]);
  const past = smoothPath(points.slice(0, TODAY + 1));
  const future = smoothPath(points.slice(TODAY));
  const area = (path: string, from: number, to: number) =>
    path && `${path}L${x(to)} ${floor}L${x(from)} ${floor}Z`;
  const ticks = width > 38 * rem ? [0, 7, 14, 21, LAST] : [0, TODAY, LAST];
  const score = scores[day] ?? 0;
  const label = (index: number) => (index === TODAY ? "今天" : monthDay(dates[index] ?? ""));

  const follow = (event: PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    const ratio = (event.clientX - box.left - inset) / (box.width - 2 * inset);
    onDay(clampDay(Math.round(ratio * LAST)));
  };
  const step = (event: KeyboardEvent) => {
    const move = STEPS[event.key];
    const target = move ? day + move : event.key === "Home" ? 0 : event.key === "End" ? LAST : null;
    if (target === null) return;
    event.preventDefault();
    onDay(clampDay(target));
  };

  return (
    <div
      ref={frame}
      className={styles.chart}
      role="slider"
      tabIndex={0}
      aria-label={`${name}风险走势，左右方向键切换日期`}
      aria-valuemin={0}
      aria-valuemax={LAST}
      aria-valuenow={day}
      aria-valuetext={`${label(day)}，风险指数 ${score}，${BANDS[bandOf(score)].label}`}
      onPointerDown={follow}
      onPointerMove={follow}
      onKeyDown={step}
    >
      {width > 0 && (
        <svg width={width} height={height} aria-hidden="true">
          {(["high", "medium", "low"] as const).map((band) => {
            const ceiling = band === "high" ? 100 : band === "medium" ? 60 : 30;
            const upper = y(ceiling);
            const lower = y(BANDS[band].floor);
            return (
              <g key={band} data-band={band}>
                <rect className={styles.band} x={0} y={upper} width={width} height={lower - upper} />
                <text className={styles.bandLabel} x={inset} y={upper + 1.35 * rem}>
                  {BANDS[band].label}
                </text>
              </g>
            );
          })}
          <text className={styles.era} x={x(TODAY) - 0.7 * rem} y={1.3 * rem} textAnchor="end">
            过去 14 天
          </text>
          <text className={styles.era} x={x(TODAY) + 0.7 * rem} y={1.3 * rem}>
            未来 14 天估算
          </text>
          <line className={styles.today} x1={x(TODAY)} x2={x(TODAY)} y1={0.3 * rem} y2={floor} />
          <path className={styles.area} d={area(past, 0, TODAY)} />
          <path className={styles.area} d={area(future, TODAY, LAST)} />
          <path className={styles.line} d={past} />
          <path className={styles.line} data-estimated d={future} />
          {ticks.map((index) => (
            <text
              key={index}
              className={styles.tick}
              data-today={index === TODAY || undefined}
              x={index === 0 ? 0 : index === LAST ? width : x(index)}
              y={height - 0.5 * rem}
              textAnchor={index === 0 ? "start" : index === LAST ? "end" : "middle"}
            >
              {label(index)}
            </text>
          ))}
          <g data-band={bandOf(score)}>
            <line className={styles.cursor} x1={x(day)} x2={x(day)} y1={top} y2={floor} />
            <circle className={styles.dot} cx={x(day)} cy={y(score)} r={0.5 * rem} />
          </g>
        </svg>
      )}
    </div>
  );
}
