import { lazy, useEffect, useRef, useState } from "react";
import { NoticeSection } from "@/features/board/NoticeSection";
import { CityPicker } from "@/features/city/CityPicker";
import { ForecastPanel } from "@/features/forecast/ForecastPanel";
import { RegionPanel } from "@/features/forecast/RegionPanel";
import { Guide } from "@/features/guide/Guide";
import { HealthTip } from "@/features/tip/HealthTip";
import { FoodCards } from "@/features/today/FoodCards";
import { TodayHero } from "@/features/today/TodayHero";
import { cityBrief, regionBrief } from "@/features/today/brief";
import { widerThan } from "@/shared/geo/places";
import { recall, remember } from "@/shared/lib/storage";
import styles from "./App.module.css";
import { LazySection } from "./LazySection";
import { notices } from "./notice";
import { RepositoryLink } from "./RepositoryLink";
import { ShareButton } from "./ShareButton";
import { linkTo, recentPlaces, usePlace } from "./usePlace";
import { riskIn, useReport } from "./useReport";

const NationPanel = lazy(() => import("@/features/nation/NationPanel"));
const CompanyPanel = lazy(() => import("@/features/board/CompanyPanel"));

const REGION_FOODS = 9;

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
  const { place, chosen, choose } = usePlace();
  const { adcode } = place;
  const home = place.level === "city" ? adcode : null;
  const { report, pending, failed, retry } = useReport(adcode);
  const [picking, setPicking] = useState(false);
  const [picked, setPicked] = useState<{ adcode: string; food: string } | null>(null);
  const detail = useRef<HTMLDivElement>(null);
  const risk = report && riskIn(report);
  const brief = report && (report.city ? cityBrief(report.city) : regionBrief(report.region));

  useEffect(() => {
    document.title = `${place.name}买菜提醒 · 安心菜篮`;
  }, [place]);

  const go = (target: string) => {
    setPicking(false);
    if (target !== adcode || !chosen) choose(target);
    scrollTo({ top: 0, behavior: "smooth" });
  };
  const inspect = (food: string) => {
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
        <span>{chosen ? "换地区" : "不是您的城市？点这里选"}</span>
      </button>
      {widerThan(place).map((region) => (
        <button key={region.adcode} type="button" className={styles.action} onClick={() => go(region.adcode)}>
          看{region.name}
        </button>
      ))}
      {brief && (
        <ShareButton
          text={`${place.name}买菜提醒：${brief.phrases.join("")}。点开看这两周的变化：`}
          url={linkTo(adcode)}
        />
      )}
    </>
  );
  const foods = Object.keys(risk?.series ?? {});
  const food = foods.find((name) => picked?.adcode === adcode && picked.food === name) ?? foods[0];
  const citySeries = food ? report?.city?.series[food] : undefined;

  return (
    <>
      <header className={styles.header}>
        <div>
          <p className={styles.brand}>
            <img src="/icon.svg" alt="" width="32" height="32" />
            安心菜篮
          </p>
          <div className={styles.tools}>
            <LargeText />
            <RepositoryLink />
          </div>
        </div>
        <p className={styles.disclaimer}>
          <strong>免责声明：</strong>
          个人学习工具，数据汇总自公开新闻报道，风险曲线为算法推演结果，仅供参考，不构成官方食品安全预警。所有代码已经开源。
        </p>
      </header>
      {report && (
        <div role="status" className={styles.notices}>
          {notices(report.meta, failed).map((text) => (
            <p key={text}>{text}</p>
          ))}
        </div>
      )}
      <main aria-busy={pending}>
        {report && risk && brief ? (
          <div className={styles.report} data-stale={risk.adcode !== adcode || undefined}>
            <TodayHero brief={brief} risk={risk} notice={report.meta.degraded_notice} actions={actions}>
              <FoodCards
                key={risk.adcode}
                series={risk.series}
                limit={report.region && REGION_FOODS}
                selected={food}
                onSelect={inspect}
              />
            </TodayHero>
            <div ref={detail}>
              {food && report.city && citySeries && (
                <ForecastPanel
                  key={`${adcode}-${food}`}
                  risk={report.city}
                  food={food}
                  series={citySeries}
                />
              )}
              {food && report.region && (
                <RegionPanel key={`${adcode}-${food}`} risk={report.region} food={food} onCity={go} />
              )}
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
        <LazySection id="nation" title="全国正在发生什么">
          <NationPanel home={home} onCity={go} />
        </LazySection>
        {report && (
          <LazySection id="company" title="问题企业">
            <CompanyPanel version={report.meta.data_version} home={home} />
          </LazySection>
        )}
        {report && <NoticeSection version={report.meta.data_version} />}
        {report && <HealthTip version={report.meta.data_version} />}
      </main>
      {report && <Guide meta={report.meta} />}
      {picking && (
        <CityPicker recent={recentPlaces()} onPick={go} onClose={() => setPicking(false)} />
      )}
    </>
  );
}
