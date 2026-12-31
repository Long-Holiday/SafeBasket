import { useMemo, useState } from "react";
import { client } from "@/shared/api/client";
import { ranking } from "@/shared/contract/curves";
import {
  type NationalEvent,
  type Timeline,
  TODAY,
} from "@/shared/contract/risk";
import { bandOf, originControl, reachNote } from "@/shared/contract/wording";
import { cityOf, nickname } from "@/shared/geo/cities";
import { monthDay } from "@/shared/lib/date";
import { MapStage } from "@/shared/map/MapStage";
import { BandBadge } from "@/shared/ui/BandBadge";
import { CityRanking } from "@/shared/ui/CityRanking";
import { EventFacts } from "@/shared/ui/EventFacts";
import { Loaded } from "@/shared/ui/Loaded";
import { Segments } from "@/shared/ui/Segments";
import { DayPlayer } from "./DayPlayer";
import styles from "./NationPanel.module.css";
import { mergeCurves, RISK_SCALE, scoresOn } from "./spread";

interface Props {
  home: string | null;
  onCity: (adcode: string) => void;
}

function EventDetail({ event, onPick }: { event: NationalEvent; onPick: (adcode: string) => void }) {
  return (
    <div className={styles.detail}>
      <h3>{event.title}</h3>
      <EventFacts event={event} control={originControl(event)} />
      {event.reach.length > 0 ? (
        <>
          <h4>波及 {event.reach.length} 城，按最高分排列</h4>
          <CityRanking
            rows={event.reach.map((item) => ({
              adcode: item.adcode,
              score: item.peak_score,
              note: reachNote(event, item),
            }))}
            onPick={onPick}
          />
        </>
      ) : (
        <p>{event.is_contained ? "整批已受控，没有流入市场。" : "目前对各城市的风险贡献都很低。"}</p>
      )}
    </div>
  );
}

function Nation({ home, onCity, timeline, events }: Props & { timeline: Timeline; events: NationalEvent[] }) {
  const [food, setFood] = useState<string | null>(null);
  const [day, setDay] = useState(TODAY);
  const [picked, setPicked] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const [eventId, setEventId] = useState<string | null>(null);

  const curves = useMemo(() => mergeCurves(timeline, food), [timeline, food]);
  const values = useMemo(() => scoresOn(curves, day), [curves, day]);
  const leaders = useMemo(() => ranking(curves, day), [curves, day]);
  const event = events.find((item) => item.event_id === eventId) ?? null;
  const shownCode = hovered ?? picked ?? home;
  const shown = shownCode ? cityOf(shownCode) : null;
  const shownScore = shown ? (values.get(shown.adcode) ?? 0) : 0;
  const active = hovered ?? picked;
  const scene = useMemo(
    () => ({
      values,
      scale: RISK_SCALE,
      labelFrom: 2,
      home,
      active,
      origin: event?.origin_adcode ?? null,
      reach: event?.reach ?? [],
    }),
    [values, home, active, event],
  );

  return (
      <MapStage
        label="风险地图"
        scene={scene}
        hint="点击城市区块，查看当地的买菜建议和风险走势。"
        uncovered="港澳台及省直管县暂无数据"
        note={event && "。实线为报道点名，虚线为模型推算。"}
        filters={
          <Segments
            label="食材筛选"
            items={[null, ...Object.keys(timeline.scores)].map((item) => ({
              value: item,
              label: item ?? "全部食材",
            }))}
            value={food}
            onPick={setFood}
          />
        }
        below={<DayPlayer dates={timeline.dates} day={day} onDay={setDay} />}
        onHover={setHovered}
        onPick={(adcode) => {
          setHovered(null);
          setPicked(null);
          onCity(adcode);
        }}
      >
          <div className={styles.callout}>
            {shown && (
              <p>
                <b>{shown.name}</b>
                <span>{shownScore} 分</span>
                <BandBadge band={bandOf(shownScore)} />
              </p>
            )}
            {!shown || shown.adcode === home ? (
              <p className={styles.hint}>从排行中选一座城市，查看它的分数</p>
            ) : (
              <button type="button" onClick={() => onCity(shown.adcode)}>
                看{shown.name}的买菜建议
              </button>
            )}
          </div>

          {event ? (
            <>
              <button type="button" className={styles.back} onClick={() => setEventId(null)}>
                返回全部事件
              </button>
              <EventDetail event={event} onPick={setPicked} />
            </>
          ) : (
            <>
              <h3>正在关注的事件（{events.length}）</h3>
              {events.length === 0 && <p>目前没有收录到仍有影响的事件。</p>}
              <ul className={styles.events}>
                {events.map((item) => (
                  <li key={item.event_id}>
                    <button type="button" onClick={() => setEventId(item.event_id)}>
                      <span>{item.title}</span>
                      <small>
                        {monthDay(item.incident_date)}，{nickname(item.origin_city)}，
                        {item.reach.length ? `波及 ${item.reach.length} 城` : "未见扩散"}
                      </small>
                    </button>
                  </li>
                ))}
              </ul>
              {leaders.length > 0 && (
                <>
                  <h3>{day === TODAY ? "今天" : monthDay(timeline.dates[day] ?? "")}分数最高的城市</h3>
                  <CityRanking
                    rows={leaders.map((item) => ({ ...item, note: cityOf(item.adcode).province }))}
                    onPick={setPicked}
                  />
                </>
              )}
            </>
          )}
      </MapStage>
  );
}

export default function NationPanel(props: Props) {
  return (
    <Loaded id="nation" what="全国地图" load={client.nation}>
      {(data) => <Nation {...props} {...data} />}
    </Loaded>
  );
}
