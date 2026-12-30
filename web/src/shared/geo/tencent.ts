import type {} from "tmap-gl-types";

const key = import.meta.env.VITE_TENCENT_MAP_KEY?.trim();
const loaded = () => window.TMap && "Map" in window.TMap;
export const mapConfigured = Boolean(key || loaded());
let pending: Promise<void> | undefined;

export function loadTencentMap(): Promise<void> {
  if (loaded()) return Promise.resolve();
  if (pending) return pending;
  pending = new Promise<void>((resolve, reject) => {
    const script = document.createElement("script");
    const finish = () => {
      clearTimeout(timer);
      script.remove();
      if (loaded()) resolve();
      else reject(new Error("腾讯地图 SDK 未加载"));
    };
    const timer = setTimeout(finish, 15000);
    script.onload = finish;
    script.onerror = finish;
    script.src = `https://map.qq.com/api/gljs?v=1.exp&key=${encodeURIComponent(key)}`;
    document.head.append(script);
  }).finally(() => {
    pending = undefined;
  });
  return pending;
}
