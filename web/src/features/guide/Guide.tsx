import type { Band, Meta } from "@/shared/contract/risk";
import { BANDS } from "@/shared/contract/wording";
import { BandBadge } from "@/shared/ui/BandBadge";
import styles from "./Guide.module.css";

const RANGES: Record<Band, string> = { low: "0–29 分", medium: "30–59 分", high: "60–100 分" };

export const Guide = ({ meta }: { meta: Meta }) => (
  <footer className={styles.guide}>
    <div className={styles.inner}>
      <h2>分数怎么看</h2>
      <ul>
        {(["low", "medium", "high"] as const).map((band) => (
          <li key={band}>
            <p>
              <BandBadge band={band} />
              <span>{RANGES[band]}</span>
            </p>
            <p>{BANDS[band].meaning}</p>
          </li>
        ))}
      </ul>
      <p>
        分数表示公开报道和物流模型推算的相对风险信号，不是抽检不合格或食用后患病的概率。
        出货情况不明时，严重事件的影响会在预计下架后逐渐减弱，有分数不代表涉事批次仍在售。
        0 分不代表食品检测合格。若产品批次在官方召回范围内，请停止食用并按通告处理，不要依据分数判断。
      </p>
      <p>
        本平台不是官方机构，内容仅供买菜参考，请以各地市场监管局正式通报为准。数据更新于 {meta.updated_at_cst}
        （北京时间），每 6 小时更新一次。
      </p>
    </div>
  </footer>
);
