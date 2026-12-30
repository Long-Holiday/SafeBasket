import { useEffect, useEffectEvent, useRef, useState } from "react";
import { cityOf, isCovered } from "@/shared/geo/cities";
import { regionAt } from "@/shared/geo/regions";
import { loadTencentMap } from "@/shared/geo/tencent";
import styles from "./ChinaMap.module.css";
import { drawRisk, type RiskView } from "./drawRisk";

interface Props extends RiskView {
  view: { close: boolean };
  onHover: (adcode: string | null) => void;
  onPick: (adcode: string) => void;
}

const cityAt = ({ latLng }: TMap.MapEvent) => regionAt(latLng.lat, latLng.lng);

export function ChinaMap({ curves, day, home, active, view, event, onHover, onPick }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const overlay = useRef<HTMLCanvasElement>(null);
  const [map, setMap] = useState<TMap.Map | null>(null);
  const [failed, setFailed] = useState(false);
  const focus = event?.origin_adcode ?? home;
  const center = view.close && isCovered(focus) ? cityOf(focus) : null;
  const click = useEffectEvent((e: TMap.MapEvent) => {
    const adcode = cityAt(e);
    if (adcode) onPick(adcode);
  });
  const hover = useEffectEvent((e: TMap.MapEvent) => onHover(cityAt(e)));

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    let disposed = false;
    let instance: TMap.Map | undefined;
    let timer: ReturnType<typeof setTimeout>;
    const fail = () => {
      if (!disposed) setFailed(true);
    };
    loadTencentMap().then(() => {
      if (disposed) return;
      const base = new TMap.Map(element, {
        center: new TMap.LatLng(33, 104),
        zoom: 4,
        viewMode: "2D",
        scrollable: false,
        showControl: false,
      });
      instance = base;
      timer = setTimeout(fail, 20000);
      base.once("tilesloaded", () => {
        clearTimeout(timer);
        if (!disposed) setMap(base);
      });
    }).catch(fail);
    return () => {
      disposed = true;
      clearTimeout(timer);
      instance?.destroy();
    };
  }, [failed]);

  useEffect(() => {
    if (!map) return;
    const pick = (e: TMap.MapEvent) => click(e);
    const preview = (e: TMap.MapEvent) => hover(e);
    map.on("click", pick);
    map.on("mousemove", preview);
    return () => {
      map.off("click", pick);
      map.off("mousemove", preview);
    };
  }, [map]);

  useEffect(() => {
    if (!map) return;
    const fit = () => {
      if (center) {
        map.setCenter(new TMap.LatLng(center.lat, center.lon));
        map.setZoom(6);
      } else {
        const bounds = new TMap.LatLngBounds(new TMap.LatLng(3.5, 73), new TMap.LatLng(54, 135));
        map.fitBounds(bounds, { padding: 12, ease: { duration: 0 } });
      }
    };
    fit();
    map.on("resize", fit);
    return () => { map.off("resize", fit); };
  }, [map, center, view]);

  useEffect(() => {
    const canvas = overlay.current;
    if (!map || !canvas) return;
    const theme = matchMedia("(prefers-color-scheme: dark)");
    let frame = 0;
    const redraw = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => drawRisk(canvas, map, { curves, day, home, active, event }));
    };
    redraw();
    map.on("bounds_changed", redraw);
    map.on("resize", redraw);
    theme.addEventListener("change", redraw);
    return () => {
      cancelAnimationFrame(frame);
      map.off("bounds_changed", redraw);
      map.off("resize", redraw);
      theme.removeEventListener("change", redraw);
    };
  }, [map, curves, day, home, active, event]);

  if (failed) {
    return (
      <div className={styles.notice}>
        腾讯地图加载失败，仍可查看城市排行和事件。
        <button type="button" onClick={() => setFailed(false)}>重新加载地图</button>
      </div>
    );
  }
  return (
    <div className={styles.frame} onPointerLeave={() => onHover(null)}>
      <div
        ref={container}
        className={styles.map}
        role="region"
        aria-label={center ? `${center.name}周边风险地图` : "全国 340 城风险地图"}
        aria-busy={!map}
      />
      <canvas className={styles.overlay} ref={overlay} aria-hidden="true" />
      {map ? (
        <div className={styles.zoom}>
          <button type="button" aria-label="放大地图" onClick={() => map.setZoom(map.getZoom() + 1)}>+</button>
          <button type="button" aria-label="缩小地图" onClick={() => map.setZoom(map.getZoom() - 1)}>−</button>
        </div>
      ) : (
        <p className={styles.loading}>正在加载腾讯地图</p>
      )}
    </div>
  );
}
