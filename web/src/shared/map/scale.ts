export type Scale = readonly { floor: number; label: string }[];

export const toneOf = (scale: Scale, value: number): number =>
  scale.findLastIndex(({ floor }) => value >= floor);
