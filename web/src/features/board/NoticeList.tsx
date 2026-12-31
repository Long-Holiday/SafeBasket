import type { Notice } from "@/shared/contract/risk";
import { monthDay } from "@/shared/lib/date";
import styles from "./Board.module.css";

export function NoticeList({ notices }: { notices: Notice[] }) {
  return (
    <ul className={styles.notices}>
      {notices.map(({ title, issuer, is_dated, summary, advice, source, findings }) => (
        <li key={source.url}>
          <h3>{title}</h3>
          <small>
            {issuer}，{is_dated ? "写明了抽检日期" : "未写抽检日期，不计入风险指数"}
          </small>
          <p>{summary}</p>
          <p>
            <b>怎么做：</b>
            {advice}
          </p>
          <details>
            <summary>
              点名 {new Set(findings.map((item) => item.company)).size} 家
            </summary>
            <ul>
              {findings.map(({ company, food, problem }) => (
                <li key={company + food}>
                  {company}
                  {food && `：${food}`}
                  {problem && `，${problem}`}
                </li>
              ))}
            </ul>
          </details>
          <a href={source.url} target="_blank" rel="noreferrer">
            看原文（{source.media}，{monthDay(source.published_at)}报道）
          </a>
        </li>
      ))}
    </ul>
  );
}
