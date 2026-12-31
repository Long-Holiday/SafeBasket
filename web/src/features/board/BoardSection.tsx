import { client } from "@/shared/api/client";
import { useResource } from "@/shared/api/useResource";
import styles from "./Board.module.css";
import { CompanyList } from "./CompanyList";
import { NoticeList } from "./NoticeList";

export function BoardSection({ version }: { version: string }) {
  const { data: board } = useResource(version, client.board);
  if (!board) return null;
  return (
    <>
      {board.companies.length > 0 && (
        <section className={styles.board} aria-labelledby="company-title">
          <div>
            <h2 id="company-title">问题企业</h2>
            <p>
              名单来自监管通报和新闻报道，只针对被点名的批次，不代表企业的其他产品有问题。生产企业可能对结果有异议，请以监管部门的最新公告为准。
            </p>
            <CompanyList companies={board.companies} />
          </div>
        </section>
      )}
      {board.notices.length > 0 && (
        <section className={styles.board} aria-labelledby="notice-title">
          <div>
            <h2 id="notice-title">未写抽检日期的通告</h2>
            <p>原文没有写明抽检日期，无法判断食品现在是否还在卖，所以不计入风险指数。</p>
            <NoticeList notices={board.notices} />
          </div>
        </section>
      )}
    </>
  );
}
