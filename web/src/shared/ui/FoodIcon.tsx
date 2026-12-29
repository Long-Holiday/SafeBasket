import type { Food } from "@/shared/contract/risk";

const CHOP =
  "M6 17c-1-6 4-12 12-12 7 0 10 4 10 9 0 6-5 7-8 9-3 3-4 5-8 4-4 0-6-5-6-10Z";
const SHAPES: Record<Food, string[]> = {
  fresh_pork: [CHOP, "M17 11a4 4 0 1 1 0 8 4 4 0 0 1 0-8Z", "M10 21c2 1 4 1 6 0"],
  frozen_pork: ["M16 4v24M5.6 10l20.8 12M5.6 22l20.8-12", "M12 6l4 4 4-4M12 26l4-4 4 4M6 15l5-2-1-5M26 17l-5 2 1 5M6 17l5 2-1 5M26 15l-5-2 1-5"],
  leafy_veg: ["M16 28C6 24 5 12 16 4c11 8 10 20 0 24Z", "M16 28V11M16 17l-4-4M16 17l4-4M16 23l-5-4M16 23l5-4"],
  storable_produce: ["M16 10c-3-3-10-2-10 6 0 7 5 12 8 12 1 0 1-1 2-1s1 1 2 1c3 0 8-5 8-12 0-8-7-9-10-6Z", "M16 10c0-3 1-5 4-6"],
  aquatic: ["M3 16c4-7 13-9 20-2l6-5c-1 5-1 9 0 14l-6-5c-7 7-16 5-20-2Z", "M9.5 14.5v.1M14 11c2 3 2 7 0 10"],
};

export const FoodIcon = ({ food }: { food: Food }) => (
  <svg viewBox="0 0 32 32" width="1.8em" height="1.8em" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {SHAPES[food].map((path) => (
      <path key={path} d={path} />
    ))}
  </svg>
);
