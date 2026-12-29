import { useEffect, useRef, useState } from "react";
import { CityPicker } from "@/features/city/CityPicker";
import { ForecastPanel } from "@/features/forecast/ForecastPanel";
import { Guide } from "@/features/guide/Guide";
import { FoodCards } from "@/features/today/FoodCards";
import { TodayHero } from "@/features/today/TodayHero";
import { verdict } from "@/features/today/verdict";
import type { CitySnapshot } from "@/shared/api/client";
import { FOODS, type Food } from "@/shared/contract/risk";
import { cityOf } from "@/shared/geo/cities";
import { recall, remember } from "@/shared/lib/storage";
import styles from "./App.module.css";
import { NationSection } from "./NationSection";
import { notices } from "./notice";
import { ShareButton } from "./ShareButton";
import { linkTo, recentCities, useCity } from "./useCity";
import { useCityRisk } from "./useCityRisk";

const riskiest = ({ city }: CitySnapshot): Food =>
  FOODS.reduce((top, food) =>
    city.series[food].today_score > city.series[top].today_score ? food : top,
  );

function LargeText() {
  const [large, setLarge] = useState(() => recall("large_text") === "1");
  useEffect(() => {
    document.documentElement.toggleAttribute("data-large", large);
    remember("large_text", large ? "1" : "0");
  }, [large]);
  return (
    <button type="button" aria-pressed={large} onClick={() => setLarge(!large)}>
      {large ? "标准字号" : "放大字号"}
    </button>
  );
}

export function App() {
  const { adcode, chosen, choose } = useCity();
  const { snapshot, pending, failed, retry } = useCityRisk(adcode);
  const [picking, setPicking] = useState(false);
  const [picked, setPicked] = useState<{ adcode: string; food: Food } | null>(null);
  const detail = useRef<HTMLDivElement>(null);
  const place = cityOf(adcode);

  useEffect(() => {
    document.title = `${place.name}买菜提醒 · 安心菜篮`;
  }, [place]);

  const go = (target: string) => {
    setPicking(false);
    if (target !== adcode || !chosen) choose(target);
    scrollTo({ top: 0, behavior: "smooth" });
  };
  const inspect = (food: Food) => {
    setPicked({ adcode, food });
    requestAnimationFrame(() => {
      const top = detail.current?.getBoundingClientRect().top ?? 0;
      if (top > innerHeight * 0.6) detail.current?.scrollIntoView({ behavior: "smooth" });
    });
  };

  const actions = (
    <>
      <button type="button" className={styles.city} onClick={() => setPicking(true)}>
        {place.name}
        <span>{chosen ? "换城市" : "不是您的城市？点这里选"}</span>
      </button>
      {snapshot && (
        <ShareButton
          text={`${place.name}买菜提醒：${verdict(snapshot.city.daily_advice).join("")}。点开看这两周的变化：`}
          url={linkTo(adcode)}
        />
      )}
    </>
  );
  const food = picked?.adcode === adcode ? picked.food : snapshot && riskiest(snapshot);

  return (
    <>
      <header className={styles.header}>
        <div>
          <p className={styles.brand}>
            <img src="/icon.svg" alt="" width="32" height="32" />
            安心菜篮
          </p>
          <LargeText />
        </div>
      </header>
      {snapshot && (
        <div role="status" className={styles.notices}>
          {notices(snapshot.meta, new Date(), failed).map((text) => (
            <p key={text}>{text}</p>
          ))}
        </div>
      )}
      <main aria-busy={pending}>
        {snapshot && food ? (
          <div className={styles.report} data-stale={snapshot.city.adcode !== adcode || undefined}>
            <TodayHero risk={snapshot.city} notice={snapshot.meta.degraded_notice} actions={actions}>
              <FoodCards series={snapshot.city.series} selected={food} onSelect={inspect} />
            </TodayHero>
            <div ref={detail}>
              <ForecastPanel key={`${adcode}-${food}`} risk={snapshot.city} food={food} />
            </div>
          </div>
        ) : (
          <div className={styles.empty}>
            <div>{actions}</div>
            {failed ? (
              <>
                <h1>数据没加载出来</h1>
                <p>请检查网络，再点下面的按钮。</p>
                <button type="button" className={styles.action} onClick={retry}>
                  重新加载
                </button>
              </>
            ) : (
              <p>正在加载{place.name}的数据</p>
            )}
          </div>
        )}
        <NationSection home={adcode} onCity={go} />
      </main>
      {snapshot && <Guide meta={snapshot.meta} />}
      {picking && (
        <CityPicker recent={recentCities()} onPick={go} onClose={() => setPicking(false)} />
      )}
    </>
  );
}
