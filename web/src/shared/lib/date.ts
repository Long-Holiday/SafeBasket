const DAY_MS = 86_400_000;
const WEEKDAYS = "日一二三四五六";
const utc = (iso: string) => new Date(`${iso}T00:00:00Z`);

export function monthDay(iso: string): string {
  const date = utc(iso);
  return `${date.getUTCMonth() + 1}月${date.getUTCDate()}日`;
}

export const weekday = (iso: string): string => `周${WEEKDAYS[utc(iso).getUTCDay()]}`;

export const daysBetween = (from: string, to: string): number =>
  Math.round((utc(to).getTime() - utc(from).getTime()) / DAY_MS);

export const chinaToday = (now: Date): string =>
  new Date(now.getTime() + 8 * 3_600_000).toISOString().slice(0, 10);
