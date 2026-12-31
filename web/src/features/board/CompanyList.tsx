import type { Company } from "@/shared/contract/risk";
import { monthDay } from "@/shared/lib/date";
import styles from "./Board.module.css";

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
          {mentions.map(({ title, is_dated, source }) => (
            <dd key={title + source.url}>
              <a href={source.url} target="_blank" rel="noreferrer">
                {title}
              </a>
              <small>
                {source.media}，{monthDay(source.published_at)}报道
                {!is_dated && "，未写抽检日期"}
              </small>
            </dd>
          ))}
        </div>
      </dl>
    </li>
  );
}

export const CompanyList = ({ companies }: { companies: Company[] }) => (
  <ul className={styles.cards}>
    {companies.map((company) => (
      <CompanyCard key={company.name} company={company} />
    ))}
  </ul>
);
