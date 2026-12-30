import source from "./regions.json" with { type: "json" };

export type Position = readonly [lon: number, lat: number];
export type Line = readonly Position[];

const [scaleX = 1, scaleY = 1] = source.scale;
const [left = 0, bottom = 0] = source.translate;

const arcs: Line[] = source.arcs.map((steps) => {
  let x = 0;
  let y = 0;
  return steps.map(([dx = 0, dy = 0]): Position => {
    x += dx;
    y += dy;
    return [left + x * scaleX, bottom + y * scaleY];
  });
});
const arcAt = (index: number): Line => (index < 0 ? arcs[~index]?.toReversed() : arcs[index]) ?? [];

export const REGIONS: ReadonlyMap<string, readonly Line[]> = new Map(
  Object.entries(source.cities).map(([adcode, rings]) => [adcode, rings.map((ring) => ring.flatMap(arcAt))]),
);

function sharedBorders() {
  const owners = arcs.map(() => new Set<string>());
  for (const [adcode, rings] of Object.entries(source.cities)) {
    for (const index of rings.flat()) owners[index < 0 ? ~index : index]?.add(adcode);
  }
  const provinces = owners.map((codes) => new Set([...codes].map((code) => code.slice(0, 2))));
  return {
    city: arcs.filter((_, i) => owners[i]?.size === 2 && provinces[i]?.size === 1),
    province: arcs.filter((_, i) => provinces[i]?.size === 2),
  };
}
export const BORDERS = sharedBorders();

function crossings(ring: Line, lat: number, lon: number): number {
  let count = 0;
  let previous = ring.at(-1);
  for (const point of ring) {
    if (previous) {
      const [x1, y1] = previous;
      const [x2, y2] = point;
      if (y1 > lat !== y2 > lat && lon < x1 + ((lat - y1) / (y2 - y1)) * (x2 - x1)) count += 1;
    }
    previous = point;
  }
  return count;
}

export function regionAt(lat: number, lon: number): string | null {
  for (const [adcode, rings] of REGIONS) {
    if (rings.reduce((total, ring) => total + crossings(ring, lat, lon), 0) % 2) return adcode;
  }
  return null;
}
