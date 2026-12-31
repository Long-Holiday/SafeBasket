import { client } from "@/shared/api/client";
import { useResource } from "@/shared/api/useResource";
import styles from "./Board.module.css";
import { NoticeList } from "./NoticeList";

export function NoticeSection({ version }: { version: string }) {
  const { data: board } = useResource(version, client.board);
  if (!board?.notices.length) return null;
  return (
    <section className={styles.board} aria-labelledby="notice-title">
      <div>
        <h2 id="notice-title">官方市监局通告</h2>
        <p>新闻转载的市场监督管理局食品抽检不合格通告。原文没写抽检日期的，无法判断食品现在是否还在卖，不计入风险指数。</p>
        <div className={styles.results}>
          <NoticeList notices={board.notices} />
        </div>
      </div>
    </section>
  );
}
