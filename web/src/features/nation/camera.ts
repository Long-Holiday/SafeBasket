export type Box = readonly [left: number, top: number, width: number, height: number];

export interface Camera {
  k: number;
  tx: number;
  ty: number;
}

export function lookAt([left, top, width, height]: Box, x: number, y: number, k: number): Camera {
  const hold = (low: number, size: number, center: number) => {
    const farthest = low + size - k * (low + size);
    const nearest = low - k * low;
    return Math.min(nearest, Math.max(farthest, low + size / 2 - k * center));
  };
  return { k, tx: hold(left, width, x), ty: hold(top, height, y) };
}

export interface Label {
  adcode: string;
  text: string;
  left: number;
  top: number;
}

export function placeLabels(candidates: Label[], width: number, height: number, em: number): Label[] {
  const taken: [number, number, number, number][] = [];
  return candidates.filter(({ text, left, top }) => {
    const half = (text.length * em) / 2 + 4;
    const box: [number, number, number, number] = [left - half, top - 0.4 * em, left + half, top + 1.7 * em];
    const inside = box[0] >= 0 && box[2] <= width && box[1] >= 0 && box[3] <= height;
    const free = taken.every(
      ([l, t, r, b]) => box[2] < l || box[0] > r || box[3] < t || box[1] > b,
    );
    if (inside && free) taken.push(box);
    return inside && free;
  });
}
