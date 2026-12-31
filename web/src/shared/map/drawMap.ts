import type { NationalEvent } from "@/shared/contract/risk";
import { CITIES } from "@/shared/geo/cities";
import { BORDERS, type Line, REGIONS } from "@/shared/geo/regions";
import { type Scale, toneOf } from "./scale";

export interface Scene {
  values: ReadonlyMap<string, number>;
  scale: Scale;
  labelFrom: number;
  home: string | null;
  active: string | null;
  origin: string | null;
  reach: Pick<NationalEvent["reach"][number], "adcode" | "relation">[];
}

const INK = "#10201a";

const northing = (lat: number) => (Math.asinh(Math.tan((lat * Math.PI) / 180)) * 180) / Math.PI;

function trace(lines: readonly Line[]): Path2D {
  const path = new Path2D();
  for (const line of lines) {
    line.forEach(([lon, lat], i) => (i ? path.lineTo(lon, northing(lat)) : path.moveTo(lon, northing(lat))));
  }
  return path;
}

const SHAPES = CITIES.map((city) => {
  const rings = REGIONS.get(city.adcode) ?? [];
  const lons = rings.flat().map(([lon]) => lon);
  const north = Math.max(...rings.flat().map(([, lat]) => lat));
  return { ...city, path: trace(rings), span: Math.max(...lons) - Math.min(...lons), north };
});
const CITY_BORDERS = trace(BORDERS.city);
const PROVINCE_BORDERS = trace(BORDERS.province);

function placement(map: TMap.Map) {
  const west = map.projectToContainer(new TMap.LatLng(18, 73));
  const east = map.projectToContainer(new TMap.LatLng(54, 135));
  const scaleX = (east.x - west.x) / (135 - 73);
  const scaleY = (east.y - west.y) / (northing(54) - northing(18));
  return new DOMMatrix([scaleX, 0, 0, scaleY, west.x - 73 * scaleX, west.y - northing(18) * scaleY]);
}

export function drawMap(canvas: HTMLCanvasElement, map: TMap.Map, scene: Scene) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const { clientWidth: width, clientHeight: height } = canvas;
  const ratio = window.devicePixelRatio;
  const pixelWidth = Math.round(width * ratio);
  const pixelHeight = Math.round(height * ratio);
  if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
  if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
  const { values, scale, labelFrom, active, home, origin: source, reach } = scene;
  const palette = getComputedStyle(canvas);
  const colors = scale.map((_, i) => palette.getPropertyValue(`--tone-${i}`).trim());
  const matrix = placement(map);
  const regions = SHAPES.map(({ adcode, name, lat, lon, path, span, north }) => {
    const { x, y } = matrix.transformPoint({ x: lon, y: northing(lat) });
    const top = matrix.transformPoint({ x: lon, y: northing(north) }).y;
    const value = values.get(adcode) ?? 0;
    const priority = adcode === active ? 3 : adcode === source ? 2 : adcode === home ? 1 : 0;
    return { adcode, name, x, y, top, path, span: span * matrix.a, value, tone: toneOf(scale, value), priority };
  }).sort((a, b) => b.priority - a.priority || b.value - a.value);

  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.lineJoin = "round";

  ctx.save();
  ctx.transform(matrix.a, matrix.b, matrix.c, matrix.d, matrix.e, matrix.f);
  const stroke = (path: Path2D, color: string, pixels: number) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = pixels / matrix.a;
    ctx.stroke(path);
  };
  ctx.globalAlpha = 0.85;
  for (const { path, tone } of regions) {
    ctx.fillStyle = colors[tone] ?? "";
    ctx.fill(path, "evenodd");
  }
  ctx.globalAlpha = 1;
  stroke(CITY_BORDERS, "white", 0.5);
  stroke(PROVINCE_BORDERS, "white", 1.5);
  for (const { path, priority } of regions) if (priority) stroke(path, INK, priority === 3 ? 3 : 2);
  ctx.restore();

  const points = new Map(regions.map((region) => [region.adcode, region]));
  const origin = source && points.get(source);
  if (origin) {
    ctx.strokeStyle = INK;
    ctx.lineWidth = 2;
    for (const { adcode, relation } of reach.slice(0, 40)) {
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

  ctx.font = `bold ${palette.fontSize} system-ui`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillStyle = INK;
  ctx.strokeStyle = "white";
  ctx.lineWidth = 4;
  const taken: { x: number; y: number; half: number }[] = [];
  for (const { name, x, y: center, top, span, value, tone, priority } of regions) {
    const text = value ? `${name} ${value}` : name;
    const half = ctx.measureText(text).width / 2 + 4;
    const fits = span >= half * 2;
    if (!priority && tone < labelFrom && !(value && fits)) continue;
    const y = fits ? center : top - 12;
    if (x < half || x + half > width || y < 16 || y > height) continue;
    if (taken.some((p) => Math.abs(x - p.x) < half + p.half && Math.abs(y - p.y) < 28)) continue;
    taken.push({ x, y, half });
    ctx.strokeText(text, x, y);
    ctx.fillText(text, x, y);
  }
}
