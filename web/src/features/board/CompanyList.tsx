import { useState } from "react";
import type { Company } from "@/shared/contract/risk";
import { monthDay } from "@/shared/lib/date";
import styles from "./Board.module.css";
import { matching } from "./search";

const FIRST = 6;

function CompanyCard({ company }: { company: Company }) {
  const { name, foods, failures, products, products_url, mentions } = company;
  return (
    <li>
      <h3>{name}</h3>
      <dl>
        {foods.length > 0 && (
          <div>
            <dt>涉及食品</dt>
            <dd>{foods.join("、")}</dd>
          </div>
        )}
        {failures.length > 0 && (
          <div>
            <dt>搜索到的不合格食品</dt>
            {failures.map(({ food, problem, url }) => (
              <dd key={food}>
                <a href={url} target="_blank" rel="noreferrer">
                  {food}
                  {problem && `（${problem}）`}
                </a>
              </dd>
            ))}
          </div>
        )}
        {products.length > 0 && products_url && (
          <div>
            <dt>代表食品（仅供辨认，不代表不合格）</dt>
            <dd>
              <a href={products_url} target="_blank" rel="noreferrer">
                {products.join("、")}
              </a>
            </dd>
          </div>
        )}
        <div>
          <dt>出处</dt>
          {mentions.map(({ title, day, is_dated, source }) => (
            <dd key={title + source.url}>
              <a href={source.url} target="_blank" rel="noreferrer">
                {title}
              </a>
              <small>
                {source.media}，{monthDay(day)}
                {is_dated ? "案发" : "报道，未写抽检日期"}
              </small>
            </dd>
          ))}
        </div>
      </dl>
    </li>
  );
}

export function CompanyList({ companies }: { companies: Company[] }) {
  const [query, setQuery] = useState("");
  const [all, setAll] = useState(false);
  const found = matching(companies, query);
  const shown = all ? found : found.slice(0, FIRST);
  return (
    <>
      <label className={styles.search}>
        查企业或食品
        <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} />
      </label>
      <p role="status">{found.length > 0 ? `共 ${found.length} 家` : "名单里没有找到，不代表检测合格"}</p>
      <ul className={styles.cards}>
        {shown.map((company) => (
          <CompanyCard key={company.name} company={company} />
        ))}
      </ul>
      {shown.length < found.length && (
        <button type="button" className={styles.more} onClick={() => setAll(true)}>
          显示全部 {found.length} 家
        </button>
      )}
    </>
  );
}
