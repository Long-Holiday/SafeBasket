import type { Company } from "@/shared/contract/risk";

export function matching(companies: Company[], query: string): Company[] {
  const words = query.trim().split(/\s+/).filter(Boolean);
  return companies.filter(({ name, foods, failures, products }) => {
    const text = [name, ...foods, ...failures.map((item) => item.food), ...products].join(" ");
    return words.every((word) => text.includes(word));
  });
}

export function countByCity(companies: Company[]): ReadonlyMap<string, number> {
  const counts = new Map<string, number>();
  for (const { adcode } of companies) {
    if (adcode) counts.set(adcode, (counts.get(adcode) ?? 0) + 1);
  }
  return counts;
}
