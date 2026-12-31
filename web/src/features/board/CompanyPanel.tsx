import { useMemo, useState } from "react";
import { client } from "@/shared/api/client";
import type { Company } from "@/shared/contract/risk";
import { cityOf } from "@/shared/geo/cities";
import { MapStage } from "@/shared/map/MapStage";
import type { Scale } from "@/shared/map/scale";
import { CityRanking } from "@/shared/ui/CityRanking";
import { Loaded } from "@/shared/ui/Loaded";
import styles from "./Board.module.css";
import { CompanyList } from "./CompanyList";
import { countByCity, matching } from "./search";

const COMPANY_SCALE: Scale = [
  { floor: 0, label: "没有被点名的企业" },
  { floor: 1, label: "1–2 家" },
  { floor: 3, label: "3–9 家" },
  { floor: 10, label: "10 家以上" },
];

type Place = { adcode: string | null };

function CompanyMap({ companies, home }: { companies: Company[]; home: string | null }) {
  const [query, setQuery] = useState("");
  const [place, setPlace] = useState<Place | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const found = useMemo(() => matching(companies, query), [companies, query]);
  const values = useMemo(() => countByCity(found), [found]);
  const active = hovered ?? place?.adcode ?? null;
  const scene = useMemo(
    () => ({ values, scale: COMPANY_SCALE, labelFrom: 1, home, active, origin: null, reach: [] }),
    [values, home, active],
  );
  const ranking = [...values]
    .map(([adcode, score]) => ({ adcode, score, note: cityOf(adcode).province }))
    .sort((a, b) => b.score - a.score);
  const unplaced = found.filter((company) => !company.adcode).length;
  const listed = place ? found.filter((company) => company.adcode === place.adcode) : found;
  const where = place ? (place.adcode ? cityOf(place.adcode).name : "地点不明") : "全国";

  return (
    <MapStage
      label="问题企业地图"
      scene={scene}
      hint="颜色只表示被点名的企业数量，不代表当地食品风险。点击城市查看名单。"
      uncovered="地点不明的企业不在图上"
      onHover={setHovered}
      onPick={(adcode) => {
        setHovered(null);
        setPlace({ adcode });
      }}
    >
      <label className={styles.search}>
        查企业或食品
        <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} />
      </label>
      <p role="status">
        {listed.length > 0
          ? `${where}：${listed.length} 家`
          : `${where}：名单里没有找到，不代表检测合格`}
      </p>
      {place && (
        <button type="button" className={styles.back} onClick={() => setPlace(null)}>
          返回全国
        </button>
      )}
      <div className={styles.results}>
        {place || query.trim() ? (
          <CompanyList companies={listed} />
        ) : (
          <>
            <CityRanking
              rows={ranking}
              limit={ranking.length}
              onPick={(adcode) => setPlace({ adcode })}
            />
            {unplaced > 0 && (
              <button
                type="button"
                className={styles.back}
                onClick={() => setPlace({ adcode: null })}
              >
                地点不明的 {unplaced} 家
              </button>
            )}
          </>
        )}
      </div>
    </MapStage>
  );
}

export default function CompanyPanel({ version, home }: { version: string; home: string | null }) {
  return (
    <Loaded id={`board-${version}`} what="问题企业名单" load={client.board}>
      {({ companies }) => (
        <>
          <p className={styles.intro}>
            名单来自监管通报和新闻报道，只针对被点名的批次，不代表企业的其他产品有问题。企业可能对结果有异议，请以监管部门的最新公告为准。
          </p>
          <CompanyMap companies={companies} home={home} />
        </>
      )}
    </Loaded>
  );
}
