import { memo, type PointerEvent, useMemo } from "react";
import type { NationalEvent } from "@/shared/contract/risk";
import atlas from "@/shared/geo/atlas.json";
import { CITIES, cityOf } from "@/shared/geo/cities";
import { useSize } from "@/shared/lib/useSize";
import { type Box, type Camera, type Label, lookAt, placeLabels } from "./camera";
import styles from "./ChinaMap.module.css";
import { type Curves, ranking, scoreOn, toneOf } from "./spread";

const VIEW = atlas.view as unknown as Box;
const [LEFT, TOP, WIDTH, HEIGHT] = VIEW;
const [ISLAND_X, ISLAND_Y, ISLAND_WIDTH, ISLAND_HEIGHT] = atlas.islandView as unknown as Box;
const REGION_ZOOM = 4.2;
const WHOLE: Camera = { k: 1, tx: 0, ty: 0 };
const OUTLINES = Object.entries(atlas.cities);
const isCapital = (adcode: string) => adcode.endsWith("0100") || adcode.endsWith("0000");

const Region = memo(({ code, d, tone }: { code: string; d: string; tone: number }) => (
  <path data-code={code} data-tone={tone} d={d} />
));

const Borders = memo(() => (
  <>
    <path className={styles.uncovered} d={atlas.uncovered} />
    <path className={styles.borders} d={atlas.borders} />
    <path className={styles.taiwan} d={atlas.taiwan}>
      <title>台湾省</title>
    </path>
    <path className={styles.diaoyu} d={atlas.diaoyu}>
      <title>钓鱼岛及其附属岛屿</title>
    </path>
    <path className={styles.sea} d={atlas.seaLines} />
  </>
));

function arc(from: string, to: string): string {
  const a = cityOf(from);
  const b = cityOf(to);
  const bend = 0.16 * Math.sign(b.x - a.x || 1);
  const cx = (a.x + b.x) / 2 + bend * (b.y - a.y);
  const cy = (a.y + b.y) / 2 - bend * (b.x - a.x);
  return `M${a.x} ${a.y}Q${cx} ${cy} ${b.x} ${b.y}`;
}

interface Props {
  curves: Curves;
  day: number;
  home: string;
  active: string | null;
  close: boolean;
  event: NationalEvent | null;
  onHover: (adcode: string | null) => void;
  onPick: (adcode: string) => void;
}

export function ChinaMap({ curves, day, home, active, close, event, onHover, onPick }: Props) {
  const [frame, { width, height, rem }] = useSize<HTMLDivElement>();
  const center = cityOf(event?.origin_adcode ?? home);
  const camera = close ? lookAt(VIEW, center.x, center.y, REGION_ZOOM) : WHOLE;

  const position = (adcode: string) => {
    const { x, y } = cityOf(adcode);
    return {
      left: ((camera.tx + camera.k * x - LEFT) / WIDTH) * width,
      top: ((camera.ty + camera.k * y - TOP) / HEIGHT) * height,
    };
  };
  const reached = event?.reach.map((item) => item.adcode) ?? [];
  const leaders = useMemo(() => ranking(curves, day), [curves, day]);
  const wanted = new Set(
    [
      active,
      home,
      event?.origin_adcode,
      ...reached.slice(0, 6),
      ...leaders.slice(0, close ? 40 : 6).map((item) => item.adcode),
      ...(close
        ? [...CITIES].sort((a, b) => +isCapital(b.adcode) - +isCapital(a.adcode)).map((c) => c.adcode)
        : []),
    ].filter((code): code is string => Boolean(code)),
  );
  const labels = placeLabels(
    [...wanted].map((adcode): Label => {
      const score = scoreOn(curves, adcode, day);
      const name = cityOf(adcode).name;
      return { adcode, text: score ? `${name} ${score}` : name, ...position(adcode) };
    }),
    width,
    height,
    0.9 * rem,
    close ? undefined : [
      ((ISLAND_X - LEFT) / WIDTH) * width,
      ((ISLAND_Y - TOP) / HEIGHT) * height,
      (ISLAND_WIDTH / WIDTH) * width,
      (ISLAND_HEIGHT / HEIGHT) * height,
    ],
  );
  const codeAt = (pointer: PointerEvent | React.MouseEvent) =>
    (pointer.target as SVGElement).dataset.code ?? null;

  return (
    <div className={styles.map} ref={frame} style={{ aspectRatio: `${WIDTH} / ${HEIGHT}` }}>
      <svg
        viewBox={VIEW.join(" ")}
        role="img"
        aria-label={close ? `${center.name}周边风险地图` : "全国 340 城风险地图，含台湾省、钓鱼岛及其附属岛屿"}
        aria-description="各城分数可在排行和城市搜索中查看"
        onPointerMove={(pointer) => pointer.pointerType === "mouse" && onHover(codeAt(pointer))}
        onPointerLeave={() => onHover(null)}
        onClick={(pointer) => {
          const code = codeAt(pointer);
          if (code) onPick(code);
        }}
      >
        <g
          className={styles.camera}
          style={{ transform: `translate(${camera.tx}px, ${camera.ty}px) scale(${camera.k})` }}
        >
          <g id="china" className={styles.cities}>
            {OUTLINES.map(([code, d]) => (
              <Region key={code} code={code} d={d} tone={toneOf(scoreOn(curves, code, day))} />
            ))}
            <Borders />
          </g>
          {active && (
            <path
              className={styles.active}
              d={atlas.cities[active as keyof typeof atlas.cities]}
            />
          )}
          {event?.reach
            .filter((item) => item.adcode !== event.origin_adcode)
            .slice(0, 40)
            .map((item) => (
              <path
                key={`${event.event_id}-${item.adcode}`}
                className={styles.arc}
                data-relation={item.relation}
                pathLength={item.relation === "inferred" ? undefined : 1}
                d={arc(event.origin_adcode, item.adcode)}
              />
            ))}
        </g>
      </svg>
      <div className={styles.overlay} aria-hidden="true">
        {labels.map(({ adcode, text, left, top, shift }) => (
          <span
            key={adcode}
            data-home={adcode === home || undefined}
            data-origin={adcode === event?.origin_adcode || undefined}
            style={{ transform: `translate(${left}px, ${top}px)` }}
          >
            <b style={{ left: shift }}>{text}</b>
          </span>
        ))}
      </div>
      {!close && (
        <div className={styles.islandNames} aria-hidden="true">
          <span>钓鱼岛</span>
          <span>台湾省</span>
        </div>
      )}
      <figure className={styles.inset}>
        <svg viewBox={atlas.seaView.join(" ")} role="img" aria-label="南海诸岛附图">
          <use href="#china" />
        </svg>
        <figcaption>南海诸岛</figcaption>
      </figure>
    </div>
  );
}
