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
        分数由公开新闻和物流模型推算，表示相对风险信号的强弱
        {meta.calibration_status === "uncalibrated" && "，不是抽检不合格的概率"}
        。0 分只说明没有收录到相关报道，不代表食品检测合格。
      </p>
      <p>
        本平台不是官方机构，内容仅供买菜参考，请以各地市场监管局正式通报为准。数据更新于 {meta.updated_at_cst}
        （北京时间），每 6 小时更新一次。
      </p>
    </div>
  </footer>
);
