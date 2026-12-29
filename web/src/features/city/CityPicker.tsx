import { useDeferredValue, useEffect, useRef, useState } from "react";
import { CITIES, type City, cityOf, isMunicipality } from "@/shared/geo/cities";
import styles from "./CityPicker.module.css";
import { groupByProvince, searchCities } from "./search";

const PROVINCES = groupByProvince(CITIES.filter((city) => !isMunicipality(city)));
const MUNICIPALITIES = CITIES.filter(isMunicipality);

interface Props {
  recent: string[];
  onPick: (adcode: string) => void;
  onClose: () => void;
}

export function CityPicker({ recent, onPick, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [input, setInput] = useState("");
  const query = useDeferredValue(input);
  const found = searchCities(CITIES, query);

  useEffect(() => dialog.current?.showModal(), []);

  const chips = (cities: readonly City[], withProvince = false) => (
    <ul className={styles.chips}>
      {cities.map((city) => (
        <li key={city.adcode}>
          <button type="button" onClick={() => onPick(city.adcode)}>
            {city.name}
            {withProvince && !isMunicipality(city) && <small>{city.province}</small>}
          </button>
        </li>
      ))}
    </ul>
  );

  return (
    <dialog
      ref={dialog}
      className={styles.dialog}
      aria-label="选择城市"
      onClose={onClose}
      onClick={(event) => event.target === dialog.current && onClose()}
    >
      <form
        className={styles.search}
        onSubmit={(event) => {
          event.preventDefault();
          const [best] = searchCities(CITIES, input);
          if (best) onPick(best.adcode);
        }}
      >
        <input
          autoFocus
          type="search"
          value={input}
          onChange={(event) => setInput(event.target.value)}
          placeholder="输入城市，如 太原 或 ty"
          aria-label="输入城市名或拼音"
          autoComplete="off"
        />
        <button type="button" onClick={onClose}>
          关闭
        </button>
      </form>
      <div className={styles.results} aria-live="polite">
        {query.trim() ? (
          found.length ? (
            chips(found, true)
          ) : (
            <p>没找到“{query}”。县城请输入所属的地级市。</p>
          )
        ) : (
          <>
            {recent.length > 0 && (
              <section>
                <h3>最近看过</h3>
                {chips(recent.map(cityOf))}
              </section>
            )}
            <section>
              <h3>直辖市</h3>
              {chips(MUNICIPALITIES)}
            </section>
            {PROVINCES.map(([province, cities]) => (
              <details key={province}>
                <summary>{province}</summary>
                {chips(cities)}
              </details>
            ))}
          </>
        )}
      </div>
    </dialog>
  );
}
