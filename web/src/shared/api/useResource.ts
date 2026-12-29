import { useEffect, useState } from "react";

interface Settled<T> {
  key: string;
  data?: T;
  failed: boolean;
}

export interface Resource<T> {
  data: T | undefined;
  pending: boolean;
  failed: boolean;
}

export function useResource<T>(key: string, load: () => Promise<T>): Resource<T> {
  const [settled, setSettled] = useState<Settled<T>>({ key: "", failed: false });
  useEffect(() => {
    let active = true;
    load().then(
      (data) => active && setSettled({ key, data, failed: false }),
      () => active && setSettled((last) => ({ key, data: last.data, failed: true })),
    );
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return {
    data: settled.data,
    pending: settled.key !== key,
    failed: settled.failed && settled.key === key,
  };
}
