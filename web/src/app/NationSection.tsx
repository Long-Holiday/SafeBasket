import { lazy, Suspense, useEffect, useRef, useState } from "react";
import styles from "./App.module.css";

const NationPanel = lazy(() => import("@/features/nation/NationPanel"));

export function NationSection(props: { home: string | null; onCity: (adcode: string) => void }) {
  const section = useRef<HTMLElement>(null);
  const [near, setNear] = useState(false);
  useEffect(() => {
    if (!section.current) return;
    const observer = new IntersectionObserver(
      ([entry]) => entry?.isIntersecting && setNear(true),
      { rootMargin: "500px" },
    );
    observer.observe(section.current);
    return () => observer.disconnect();
  }, []);
  return (
    <section ref={section} className={styles.nation} aria-labelledby="nation-title">
      <div>
        <h2 id="nation-title">全国正在发生什么</h2>
        {near && (
          <Suspense fallback={null}>
            <NationPanel {...props} />
          </Suspense>
        )}
      </div>
    </section>
  );
}
