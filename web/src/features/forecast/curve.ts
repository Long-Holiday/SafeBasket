export type Point = readonly [x: number, y: number];

export function smoothPath(points: readonly Point[]): string {
  const [first, ...rest] = points;
  if (!first) return "";
  const slopes = points.slice(1).map(([x, y], i) => {
    const [px, py] = points[i] as Point;
    return (y - py) / (x - px);
  });
  const tangents = points.map((_, i) => {
    const before = slopes[i - 1] ?? 0;
    const after = slopes[i] ?? 0;
    return before * after <= 0 ? 0 : (2 * before * after) / (before + after);
  });
  return rest.reduce((path, [x, y], i) => {
    const [px, py] = points[i] as Point;
    const third = (x - px) / 3;
    const c1 = py + third * (tangents[i] ?? 0);
    const c2 = y - third * (tangents[i + 1] ?? 0);
    return `${path}C${px + third} ${c1} ${x - third} ${c2} ${x} ${y}`;
  }, `M${first[0]} ${first[1]}`);
}
