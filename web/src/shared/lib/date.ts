const WEEKDAYS = "日一二三四五六";
const utc = (iso: string) => new Date(`${iso}T00:00:00Z`);

export function monthDay(iso: string): string {
  const date = utc(iso);
  return `${date.getUTCMonth() + 1}月${date.getUTCDate()}日`;
}

export const weekday = (iso: string): string => `周${WEEKDAYS[utc(iso).getUTCDay()]}`;
