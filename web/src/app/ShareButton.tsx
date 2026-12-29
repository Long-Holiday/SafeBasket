import { useState } from "react";
import styles from "./App.module.css";

async function share(text: string, url: string): Promise<string> {
  if (navigator.share && matchMedia("(pointer: coarse)").matches) {
    await navigator.share({ text, url });
    return "";
  }
  await navigator.clipboard.writeText(`${text} ${url}`);
  return "已复制，去微信粘贴给家人";
}

export function ShareButton({ text, url }: { text: string; url: string }) {
  const [result, setResult] = useState("");
  const send = () =>
    share(text, url).then(setResult, (error: Error) =>
      setResult(error.name === "AbortError" ? "" : `请手动复制链接：${url}`),
    );
  return (
    <>
      <button type="button" className={styles.action} onClick={send}>
        发给家人
      </button>
      <span role="status" className={styles.shared}>
        {result}
      </span>
    </>
  );
}
