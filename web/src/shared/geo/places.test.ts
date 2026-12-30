import { expect, it } from "vitest";
import { CITIES, isMunicipality } from "./cities";
import { covers, NATION, placeOf, widerThan } from "./places";

it("直辖市只有四个，同名的吉林市不算", () => {
  expect(CITIES.filter(isMunicipality).map(({ name }) => name)).toEqual(["北京", "天津", "上海", "重庆"]);
});

it("每座城市都能放大到全国，非直辖市还能放大到所属省份", () => {
  for (const city of CITIES) {
    const { adcode, province } = city;
    const wider = widerThan(placeOf(adcode));
    expect(wider.at(-1)).toBe(NATION);
    expect(wider.length).toBe(isMunicipality(city) ? 1 : 2);
    expect(wider.every((region) => covers(region, adcode))).toBe(true);
    if (wider.length === 2) expect(wider[0]?.name.startsWith(province)).toBe(true);
  }
});
