import { client } from "@/shared/api/client";
import { useResource } from "@/shared/api/useResource";
import styles from "./HealthTip.module.css";

export function HealthTip({ version }: { version: string }) {
  const { data: tip } = useResource(version, client.healthTip);
  if (!tip) return null;
  const { evidence } = tip;
  return (
    <section className={styles.tip} aria-labelledby="tip-title">
      <div>
        <h2 id="tip-title">健康小贴士</h2>
        <h3>{tip.title}</h3>
        <dl>
          <div>
            <dt>很多人这样做</dt>
            <dd>{tip.misconception}</dd>
          </div>
          <div>
            <dt>研究怎么说</dt>
            <dd>{tip.fact}</dd>
          </div>
          <div>
            <dt>建议这样做</dt>
            <dd>{tip.action}</dd>
          </div>
        </dl>
        <a href={`https://pubmed.ncbi.nlm.nih.gov/${evidence.pmid}/`} target="_blank" rel="noreferrer">
          <span>查看论文依据（英文）</span>
          <cite lang="en">
            {evidence.title} {evidence.journal}, {evidence.year}
          </cite>
        </a>
        <p>由 AI 根据论文摘要整理，不能代替医生的建议。身体不适或有慢性病，请先咨询医生。</p>
      </div>
    </section>
  );
}
