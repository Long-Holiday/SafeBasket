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

const COMPANY_SCALE: Scale = [
  { floor: 0, label: "没有被点名的企业" },
  { floor: 1, label: "1–2 家" },
  { floor: 3, label: "3–9 家" },
  { floor: 10, label: "10 家以上" },
];

function countByCity(companies: Company[]): ReadonlyMap<string, number> {
  const counts = new Map<string, number>();
  for (const { adcode } of companies) counts.set(adcode, (counts.get(adcode) ?? 0) + 1);
  return counts;
}

function CompanyMap({ companies, home }: { companies: Company[]; home: string | null }) {
  const [place, setPlace] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const values = useMemo(() => countByCity(companies), [companies]);
  const active = hovered ?? place;
  const scene = useMemo(
    () => ({ values, scale: COMPANY_SCALE, labelFrom: 1, home, active, origin: null, reach: [] }),
    [values, home, active],
  );
  const ranking = [...values]
    .map(([adcode, score]) => ({ adcode, score, note: cityOf(adcode).province }))
    .sort((a, b) => b.score - a.score);
  const listed = place ? companies.filter((company) => company.adcode === place) : companies;
  const where = place ? cityOf(place).name : "全国";

  return (
    <MapStage
      label="问题企业地图"
      scene={scene}
      hint="颜色只表示被点名的企业数量，不代表当地食品风险。点击城市查看名单。"
      onHover={setHovered}
      onPick={(adcode) => {
        setHovered(null);
        setPlace(adcode);
      }}
    >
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
        {place ? (
          <CompanyList companies={listed} />
        ) : (
          <CityRanking rows={ranking} limit={ranking.length} onPick={setPlace} />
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
