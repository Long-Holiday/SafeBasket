import type { NationalEvent } from "@/shared/contract/risk";
import { CITIES } from "@/shared/geo/cities";
import { type Curves, scoreOn, toneOf, TONES } from "./spread";

export interface RiskView {
  curves: Curves;
  day: number;
  home: string;
  active: string | null;
  event: NationalEvent | null;
}

export function drawRisk(canvas: HTMLCanvasElement, map: TMap.Map, view: RiskView) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const { clientWidth: width, clientHeight: height } = canvas;
  const ratio = window.devicePixelRatio;
  const pixelWidth = Math.round(width * ratio);
  const pixelHeight = Math.round(height * ratio);
  if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
  if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const { curves, day, active, home, event } = view;
  const palette = getComputedStyle(canvas);
  const colors = TONES.map((_, i) => palette.getPropertyValue(`--tone-${i}`).trim());
  const points = new Map(CITIES.map((city) => {
    const { adcode, name, lat, lon } = city;
    const { x, y } = map.projectToContainer(new TMap.LatLng(lat, lon));
    const score = scoreOn(curves, adcode, day);
    const priority = adcode === active ? 3 : adcode === event?.origin_adcode ? 2 : adcode === home ? 1 : 0;
    return [adcode, { name, x, y, score, priority }];
  }));

  ctx.strokeStyle = "#10201a";
  const origin = event && points.get(event.origin_adcode);
  if (origin) {
    ctx.lineWidth = 2;
    for (const { adcode, relation } of event.reach.slice(0, 40)) {
      const to = points.get(adcode);
      if (!to || to === origin) continue;
      ctx.setLineDash(relation === "inferred" ? [4, 5] : []);
      ctx.beginPath();
      ctx.moveTo(origin.x, origin.y);
      ctx.quadraticCurveTo(
        (origin.x + to.x) / 2,
        (origin.y + to.y) / 2 - Math.abs(to.x - origin.x) * 0.16,
        to.x,
        to.y,
      );
      ctx.stroke();
    }
    ctx.setLineDash([]);
  }

  const visible = [...points.values()]
    .filter(({ x, y }) => x >= 0 && x <= width && y >= 0 && y <= height)
    .sort((a, b) => a.priority - b.priority || a.score - b.score);
  for (const { x, y, score, priority } of visible) {
    ctx.beginPath();
    ctx.arc(x, y, priority ? 8 : score ? 6 : 3, 0, Math.PI * 2);
    ctx.fillStyle = colors[toneOf(score)] ?? "#dfe7e1";
    ctx.fill();
    ctx.lineWidth = priority ? 3 : 1;
    ctx.stroke();
  }

  ctx.font = `bold ${palette.fontSize} system-ui`;
  ctx.textAlign = "center";
  ctx.fillStyle = "#10201a";
  ctx.strokeStyle = "white";
  ctx.lineWidth = 4;
  ctx.lineJoin = "round";
  const taken: { x: number; y: number; half: number }[] = [];
  for (const { name, x, y, score, priority } of visible.reverse()) {
    if (!priority && !score) continue;
    const text = score ? `${name} ${score}` : name;
    const half = ctx.measureText(text).width / 2 + 4;
    if (x < half || x + half > width || y < 36) continue;
    if (taken.some((p) => Math.abs(x - p.x) < half + p.half && Math.abs(y - p.y) < 32)) continue;
    taken.push({ x, y, half });
    ctx.strokeText(text, x, y - 13);
    ctx.fillText(text, x, y - 13);
  }
}
