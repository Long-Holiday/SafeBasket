import styles from "./Segments.module.css";

interface Props<T> {
  label: string;
  items: readonly { value: T; label: string }[];
  value: T;
  onPick: (value: T) => void;
}

export const Segments = <T,>({ label, items, value, onPick }: Props<T>) => (
  <div role="group" aria-label={label} className={styles.segments}>
    {items.map((item) => (
      <button
        key={item.label}
        type="button"
        aria-pressed={item.value === value}
        onClick={() => onPick(item.value)}
      >
        {item.label}
      </button>
    ))}
  </div>
);
