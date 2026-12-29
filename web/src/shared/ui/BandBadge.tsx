import type { Band } from "@/shared/contract/risk";
import { BANDS } from "@/shared/contract/wording";
import styles from "./BandBadge.module.css";

const SIGNS: Record<Band, string[]> = {
  low: ["M10 2a8 8 0 1 1 0 16 8 8 0 0 1 0-16Z", "M6.5 10h7"],
  medium: ["M10 2 19 17.5H1Z", "M10 7.5v4.5M10 14.6v.1"],
  high: ["M6.5 2h7L18 6.5v7L13.5 18h-7L2 13.5v-7Z", "M7 7l6 6M13 7l-6 6"],
};

export const BandBadge = ({ band }: { band: Band }) => (
  <span className={styles.badge} data-band={band}>
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <path className={styles.shape} d={SIGNS[band][0]} />
      <path className={styles.sign} d={SIGNS[band][1]} />
    </svg>
    {BANDS[band].label}
  </span>
);
