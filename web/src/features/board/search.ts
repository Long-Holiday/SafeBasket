import type { Company } from "@/shared/contract/risk";

export function matching(companies: Company[], query: string): Company[] {
  const words = query.trim().split(/\s+/).filter(Boolean);
  return companies.filter(({ name, foods, failures, products }) => {
    const text = [name, ...foods, ...failures.map((item) => item.food), ...products].join(" ");
    return words.every((word) => text.includes(word));
  });
}
