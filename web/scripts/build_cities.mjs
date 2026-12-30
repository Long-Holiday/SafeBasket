import { readFile, writeFile } from "node:fs/promises";
import { pinyin } from "pinyin-pro";

const reference = JSON.parse(
  await readFile(new URL("../../data_ref/cities_340.json", import.meta.url), "utf8"),
);
const ETHNIC =
  "朝鲜|土家|苗|藏|羌|彝|布依|侗|哈尼|壮|傣|白|景颇|傈僳|回|蒙古|柯尔克孜|哈萨克";
const SUFFIX = new RegExp(`(市|地区|盟|((${ETHNIC})族?)+自治州)$`);

const cities = reference.map(({ adcode, city, province, pinyin: full, lat, lon }) => {
  const name = city.replace(SUFFIX, "");
  const syllables = pinyin(name, { toneType: "none", type: "array", v: true });
  const initials = syllables.map((syllable) => syllable[0]).join("");
  return {
    adcode,
    name,
    province: province.replace(/(省|市|壮族自治区|回族自治区|维吾尔自治区|自治区)$/, ""),
    pinyin: full,
    initials: full.startsWith(initials[0]) ? initials : full[0] + initials.slice(1),
    lat,
    lon,
  };
});

await writeFile(
  new URL("../src/shared/geo/cities.json", import.meta.url),
  `[\n${cities.map((city) => JSON.stringify(city)).join(",\n")}\n]\n`,
);
