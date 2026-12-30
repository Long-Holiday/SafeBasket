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

export function placeLabels(candidates: Label[], width: number, height: number, em: number, islands?: Box) {
  const taken: [number, number, number, number][] = [];
  return candidates.flatMap((label) => {
    const { text, left, top } = label;
    const half = (text.length * em) / 2 + 4;
    const bottom = top + 1.7 * em;
    const shift = islands && bottom >= islands[1] && top <= islands[1] + islands[3]
      ? Math.min(0, islands[0] - left - half)
      : 0;
    const box: [number, number, number, number] = [left + shift - half, top - 0.4 * em, left + shift + half, bottom];
    const inside = box[0] >= 0 && box[2] <= width && box[1] >= 0 && box[3] <= height;
    const free = taken.every(
      ([l, t, r, b]) => box[2] < l || box[0] > r || box[3] < t || box[1] > b,
    );
    if (!inside || !free) return [];
    taken.push(box);
    return [{ ...label, shift }];
  });
}
