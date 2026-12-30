import { useDeferredValue, useEffect, useRef, useState } from "react";
import { CITIES, type City, isMunicipality } from "@/shared/geo/cities";
import { NATION, placeOf, provinceOf } from "@/shared/geo/places";
import styles from "./CityPicker.module.css";
import { groupByProvince, searchCities, searchRegions } from "./search";

const PROVINCES = groupByProvince(CITIES.filter((city) => !isMunicipality(city)));
const MUNICIPALITIES = CITIES.filter(isMunicipality);

interface Option {
  adcode: string;
  name: string;
  note?: string;
}

const withProvince = (city: City): Option =>
  isMunicipality(city) ? city : { ...city, note: city.province };
const search = (input: string): Option[] => [
  ...searchRegions(input).map((region) => ({ ...region, note: "汇总" })),
  ...searchCities(CITIES, input).map(withProvince),
];

interface Props {
  recent: string[];
  onPick: (adcode: string) => void;
  onClose: () => void;
}

export function CityPicker({ recent, onPick, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [input, setInput] = useState("");
  const query = useDeferredValue(input);
  const found = search(query);

  useEffect(() => dialog.current?.showModal(), []);

  const chips = (options: readonly Option[]) => (
    <ul className={styles.chips}>
      {options.map(({ adcode, name, note }) => (
        <li key={adcode}>
          <button type="button" onClick={() => onPick(adcode)}>
            {name}
            {note && <small>{note}</small>}
          </button>
        </li>
      ))}
    </ul>
  );

  return (
    <dialog
      ref={dialog}
      className={styles.dialog}
      aria-label="选择地区"
      onClose={onClose}
      onClick={(event) => event.target === dialog.current && onClose()}
    >
      <form
        className={styles.search}
        onSubmit={(event) => {
          event.preventDefault();
          const [best] = search(input);
          if (best) onPick(best.adcode);
        }}
      >
        <input
          autoFocus
          type="search"
          value={input}
          onChange={(event) => setInput(event.target.value)}
          placeholder="输入城市或省份，如 太原 或 ty"
          aria-label="输入城市名、拼音或省份"
          autoComplete="off"
        />
        <button type="button" onClick={onClose}>
          关闭
        </button>
      </form>
      <div className={styles.results} aria-live="polite">
        {query.trim() ? (
          found.length ? (
            chips(found)
          ) : (
            <p>没找到“{query}”。县城请输入所属的地级市。</p>
          )
        ) : (
          <>
            <section>
              <h3>汇总</h3>
              {chips([NATION])}
            </section>
            {recent.length > 0 && (
              <section>
                <h3>最近看过</h3>
                {chips(recent.map(placeOf))}
              </section>
            )}
            <section>
              <h3>直辖市</h3>
              {chips(MUNICIPALITIES)}
            </section>
            {PROVINCES.map(([province, cities]) => (
              <details key={province}>
                <summary>{province}</summary>
                {chips([provinceOf(cities[0]?.adcode ?? ""), ...cities].filter((item) => item !== undefined))}
              </details>
            ))}
          </>
        )}
      </div>
    </dialog>
  );
}
