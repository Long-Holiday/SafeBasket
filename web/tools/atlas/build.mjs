import { readFile, writeFile } from "node:fs/promises";
import mapshaper from "mapshaper";

const SOURCE = "https://geo.datav.aliyun.com/areas_v3/bound/100000_full_city.json";
const SANSHA = "460300";
const [cached] = process.argv.slice(2);

async function districts() {
  if (cached) return JSON.parse(await readFile(cached, "utf8"));
  const response = await fetch(SOURCE);
  if (!response.ok) throw new Error(`DataV.GeoAtlas: HTTP ${response.status}`);
  return response.json();
}

const reference = JSON.parse(
  await readFile(new URL("../../../data_ref/cities_340.json", import.meta.url), "utf8"),
);
const covered = new Set(reference.map(({ adcode }) => adcode));
const regionOf = (adcode) =>
  [String(adcode), `${String(adcode).slice(0, 2)}0000`].find((code) => covered.has(code));

const features = (await districts()).features.flatMap(({ geometry, properties }) => {
  const id = regionOf(properties.adcode);
  return id ? [{ type: "Feature", geometry, properties: { id } }] : [];
});
const output = await mapshaper.applyCommands(
  [
    "-i areas.json",
    "-dissolve id",
    "-explode",
    `-simplify variable percentage='id == "${SANSHA}" ? 1 : 0.08' weighted keep-shapes`,
    "-clean",
    "-dissolve id",
    "-o regions.json format=topojson quantization=30000 id-field=id",
  ].join(" "),
  { "areas.json": JSON.stringify({ type: "FeatureCollection", features }) },
);
const { transform, arcs, objects } = JSON.parse(output["regions.json"]);
const cities = Object.fromEntries(
  objects.areas.geometries.map(({ id, type, arcs: shape }) => [id, type === "Polygon" ? shape : shape.flat()]),
);
const missing = [...covered].filter((adcode) => !cities[adcode]?.length);
if (missing.length) throw new Error(`Cities without geometry: ${missing}`);

await writeFile(
  new URL("../../src/shared/geo/regions.json", import.meta.url),
  JSON.stringify({ ...transform, arcs, cities }),
);
