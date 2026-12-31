import { type ReactNode, useState } from "react";
import { cityOf, isCovered } from "@/shared/geo/cities";
import { mapConfigured } from "@/shared/geo/tencent";
import { Segments } from "@/shared/ui/Segments";
import { ChinaMap } from "./ChinaMap";
import type { Scene } from "./drawMap";
import styles from "./MapStage.module.css";

const WIDE = { close: false };
const CLOSE = { close: true };

interface Props {
  label: string;
  scene: Scene;
  hint: string;
  uncovered?: string;
  note?: string | null;
  filters?: ReactNode;
  below?: ReactNode;
  children: ReactNode;
  onHover: (adcode: string | null) => void;
  onPick: (adcode: string) => void;
}

export function MapStage({ label, scene, hint, uncovered, note, filters, below, children, onHover, onPick }: Props) {
  const [view, setView] = useState(WIDE);
  const focus = scene.origin ?? scene.home;
  return (
    <>
      <div className={styles.filters}>
        {filters}
        {mapConfigured && isCovered(focus) && (
          <Segments
            label={`${label}范围`}
            items={[
              { value: WIDE, label: "全国" },
              { value: CLOSE, label: `${cityOf(focus).name}周边` },
            ]}
            value={view}
            onPick={setView}
          />
        )}
      </div>
      <div className={styles.stage}>
        <div>
          {mapConfigured ? (
            <>
              <ChinaMap
                label={label}
                scene={scene}
                focus={focus}
                view={view}
                onHover={onHover}
                onPick={onPick}
              />
              <p className={styles.source}>{hint}</p>
              <ul className={styles.legend} aria-label={`${label}图例`}>
                {scene.scale.map((tone, index) => (
                  <li key={tone.label} data-tone={index}>
                    {tone.label}
                  </li>
                ))}
                {uncovered && <li>{uncovered}</li>}
              </ul>
              <p className={styles.source}>
                底图：<a href="https://lbs.qq.com/" target="_blank" rel="noreferrer">腾讯位置服务</a>
                {note}
              </p>
            </>
          ) : (
            <p>未配置腾讯地图 Key，仍可查看旁边的列表。</p>
          )}
          {below}
        </div>
        <aside className={styles.side}>{children}</aside>
      </div>
    </>
  );
}
