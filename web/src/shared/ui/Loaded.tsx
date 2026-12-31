import { type ReactNode, useState } from "react";
import { useResource } from "@/shared/api/useResource";
import styles from "./Loaded.module.css";

interface Props<T> {
  id: string;
  what: string;
  load: () => Promise<T>;
  children: (data: T) => ReactNode;
}

export function Loaded<T>({ id, what, load, children }: Props<T>) {
  const [attempt, setAttempt] = useState(0);
  const { data, failed } = useResource(`${id}-${attempt}`, load);
  if (data) return children(data);
  if (!failed) return <p className={styles.placeholder}>正在加载{what}</p>;
  return (
    <div className={styles.placeholder}>
      <p>{what}没加载出来，请检查网络。</p>
      <button type="button" onClick={() => setAttempt(attempt + 1)}>
        重新加载
      </button>
    </div>
  );
}
