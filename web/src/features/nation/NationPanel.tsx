import { useMemo, useState } from "react";
import { client } from "@/shared/api/client";
import { useResource } from "@/shared/api/useResource";
import {
  type NationalEvent,
  type Relation,
  type Timeline,
  TODAY,
} from "@/shared/contract/risk";
import { bandOf } from "@/shared/contract/wording";
import { cityOf, nickname } from "@/shared/geo/cities";
import { mapConfigured } from "@/shared/geo/tencent";
import { monthDay } from "@/shared/lib/date";
import { BandBadge } from "@/shared/ui/BandBadge";
import { EventFacts } from "@/shared/ui/EventFacts";
import { ChinaMap } from "./ChinaMap";
import { DayPlayer } from "./DayPlayer";
import styles from "./NationPanel.module.css";
import { mergeCurves, ranking, scoreOn, TONES } from "./spread";

const RELATIONS: Record<Relation, string> = {
  local: "事发地",
  explicit_destination: "报道点名",
  inferred: "模型推算",
};
const LISTED = 8;

interface Props {
  home: string;
  onCity: (adcode: string) => void;
}

function Ranking({ rows, onPick }: { rows: { adcode: string; score: number; note: string }[]; onPick: (adcode: string) => void }) {
  return (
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
}

function EventDetail({ event, onPick }: { event: NationalEvent; onPick: (adcode: string) => void }) {
  return (
    <div className={styles.detail}>
      <h3>{event.title}</h3>
      <EventFacts event={event} />
      {event.reach.length > 0 ? (
        <>
          <h4>波及 {event.reach.length} 城，按最高分排列</h4>
          <Ranking
            rows={event.reach.map((item) => ({
              adcode: item.adcode,
              score: item.peak_score,
              note: RELATIONS[item.relation],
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
  const [view, setView] = useState({ close: false });
  const [picked, setPicked] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const [eventId, setEventId] = useState<string | null>(null);

  const curves = useMemo(() => mergeCurves(timeline, food), [timeline, food]);
  const leaders = useMemo(() => ranking(curves, day), [curves, day]);
  const event = events.find((item) => item.event_id === eventId) ?? null;
  const shown = cityOf(hovered ?? picked ?? home);
  const shownScore = scoreOn(curves, shown.adcode, day);
  const regionName = event ? nickname(event.origin_city) : cityOf(home).name;

  return (
    <>
      <div className={styles.filters}>
        <div role="group" aria-label="食材筛选" className={styles.segments}>
          {[null, ...Object.keys(timeline.scores)].map((item) => (
            <button key={item} type="button" aria-pressed={food === item} onClick={() => setFood(item)}>
              {item ?? "全部食材"}
            </button>
          ))}
        </div>
        {mapConfigured && (
          <div role="group" aria-label="地图范围" className={styles.segments}>
            <button type="button" aria-pressed={!view.close} onClick={() => setView({ close: false })}>
              全国
            </button>
            <button type="button" aria-pressed={view.close} onClick={() => setView({ close: true })}>
              {regionName}周边
            </button>
          </div>
        )}
      </div>

      <div className={styles.stage}>
        <div>
          {mapConfigured ? (
            <>
              <ChinaMap
                curves={curves}
                day={day}
                home={home}
                active={hovered ?? picked}
                view={view}
                event={event}
                onHover={setHovered}
                onPick={(adcode) => {
                  setHovered(null);
                  setPicked(null);
                  onCity(adcode);
                }}
              />
              <p className={styles.source}>点击地图，按最近的城市中心查看买菜建议和风险走势。</p>
              <ul className={styles.legend} aria-label="图例">
                {TONES.map((tone, index) => (
                  <li key={tone.label} data-tone={index}>
                    {tone.label}
                  </li>
                ))}
                <li>港澳台及省直管县暂无数据</li>
              </ul>
              <p className={styles.source}>
                底图：<a href="https://lbs.qq.com/" target="_blank" rel="noreferrer">腾讯位置服务</a>
                {event && "。实线为报道点名，虚线为模型推算。"}
              </p>
            </>
          ) : (
            <p>未配置腾讯地图 Key，仍可按日期查看城市排行和事件。</p>
          )}
          <DayPlayer dates={timeline.dates} day={day} onDay={setDay} />
        </div>

        <aside className={styles.side}>
          <div className={styles.callout}>
            <p>
              <b>{shown.name}</b>
              <span>{shownScore} 分</span>
              <BandBadge band={bandOf(shownScore)} />
            </p>
            {shown.adcode === home ? (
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
                  <Ranking
                    rows={leaders.map((item) => ({ ...item, note: cityOf(item.adcode).province }))}
                    onPick={setPicked}
                  />
                </>
              )}
            </>
          )}
        </aside>
      </div>
    </>
  );
}

export default function NationPanel(props: Props) {
  const [attempt, setAttempt] = useState(0);
  const { data, failed } = useResource(`nation-${attempt}`, client.nation);
  if (data) return <Nation {...props} {...data} />;
  if (!failed) return <p className={styles.placeholder}>正在加载全国地图</p>;
  return (
    <div className={styles.placeholder}>
      <p>全国数据没加载出来，请检查网络。</p>
      <button type="button" onClick={() => setAttempt(attempt + 1)}>
        重新加载
      </button>
    </div>
  );
}
