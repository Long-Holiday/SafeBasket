import { type ReactNode, Suspense, useEffect, useRef, useState } from "react";
import styles from "./App.module.css";

interface Props {
  id: string;
  title: string;
  children: ReactNode;
}

export function LazySection({ id, title, children }: Props) {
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
    <section ref={section} className={styles.lazy} aria-labelledby={`${id}-title`}>
      <div>
        <h2 id={`${id}-title`}>{title}</h2>
        {near && <Suspense fallback={null}>{children}</Suspense>}
      </div>
    </section>
  );
}
