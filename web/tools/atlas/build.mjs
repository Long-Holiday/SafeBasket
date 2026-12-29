import { readFile, writeFile } from "node:fs/promises";
import mapshaper from "mapshaper";
import { pinyin } from "pinyin-pro";
import { feature, mesh } from "topojson-client";

const SOURCE = "https://geo.datav.aliyun.com/areas_v3/bound";
const ALBERS = "+proj=aea +lat_1=25 +lat_2=47 +lat_0=36 +lon_0=105 +ellps=WGS84";
const WIDTH = 5000;
const SANSHA = "460300";
const UNCOVERED_REGIONS = new Set(["71", "81", "82"]);

const load = async (name) => (await fetch(`${SOURCE}/${name}.json`)).json();
const collection = (features) => JSON.stringify({ type: "FeatureCollection", features });
const reference = JSON.parse(
  await readFile(new URL("../../../data_ref/cities_340.json", import.meta.url), "utf8"),
);
const ETHNIC =
  "朝鲜|土家|苗|藏|羌|彝|布依|侗|哈尼|壮|傣|白|景颇|傈僳|回|蒙古|柯尔克孜|哈萨克";
const SUFFIX = new RegExp(`(市|地区|盟|((${ETHNIC})族?)+自治州)$`);
const covered = new Set(reference.map((city) => city.adcode));

function regionOf(adcode) {
  const code = String(adcode);
  const municipality = `${code.slice(0, 2)}0000`;
  if (covered.has(code)) return code;
  return covered.has(municipality) || UNCOVERED_REGIONS.has(code.slice(0, 2)) ? municipality : code;
}

const [districts, provinces] = await Promise.all([load("100000_full_city"), load("100000_full")]);
const areas = districts.features.map(({ geometry, properties }) => ({
  type: "Feature",
  geometry,
  properties: { id: regionOf(properties.adcode) },
}));
const seaLines = provinces.features.filter((item) => item.properties.adcode === "100000_JD");
const centers = reference.map(({ adcode, lon, lat }) => ({
  type: "Feature",
  geometry: { type: "Point", coordinates: [lon, lat] },
  properties: { id: adcode },
}));

const run = async (commands, files) => {
  const input = Object.fromEntries(
    Object.entries(files).map(([name, features]) => [name, collection(features)]),
  );
  const output = await mapshaper.applyCommands(commands.join(" "), input);
  return JSON.parse(output["out.json"]);
};
const project = async (features) =>
  (await run(["-i in.json", `-proj ${ALBERS}`, "-o out.json format=geojson"], { "in.json": features }))
    .features;

const [topology, sea, points] = await Promise.all([
  run(
    [
      "-i areas.json",
      "-dissolve id",
      `-proj ${ALBERS}`,
      "-simplify 3.2% weighted keep-shapes",
      "-clean",
      "-o out.json format=topojson quantization=100000",
    ],
    { "areas.json": areas },
  ),
  project(seaLines),
  project(centers),
]);
const layer = topology.objects.areas;
const regions = feature(topology, layer).features;

const flatten = (coordinates) =>
  typeof coordinates[0] === "number" ? [coordinates] : coordinates.flatMap(flatten);
const extent = (features) => {
  const all = features.flatMap((item) => flatten(item.geometry.coordinates));
  const xs = all.map(([x]) => x);
  const ys = all.map(([, y]) => y);
  const min = (values) => values.reduce((a, b) => Math.min(a, b));
  const max = (values) => values.reduce((a, b) => Math.max(a, b));
  return { left: min(xs), right: max(xs), bottom: min(ys), top: max(ys) };
};

const land = extent(regions.filter((item) => item.properties.id !== SANSHA));
const scale = WIDTH / (land.right - land.left);
const place = ([x, y]) => [
  Math.round((x - land.left) * scale),
  Math.round((land.top - y) * scale),
];

function trace(line, closed) {
  let [px, py] = place(line[0]);
  let path = `M${px} ${py}l`;
  const steps = [];
  for (const point of closed ? line.slice(1, -1) : line.slice(1)) {
    const [x, y] = place(point);
    if (x === px && y === py) continue;
    steps.push(`${x - px} ${y - py}`);
    [px, py] = [x, y];
  }
  if (!steps.length) return closed ? `${path}2 0 0 2z` : "";
  path += steps.join(" ").replaceAll(" -", "-");
  return closed ? `${path}z` : path;
}
const polygons = ({ type, coordinates }) => (type === "Polygon" ? [coordinates] : coordinates);
const outline = (item) =>
  polygons(item.geometry)
    .flat()
    .map((ring) => trace(ring, true))
    .join("");

const provinceBorders = mesh(
  topology,
  layer,
  (a, b) => a === b || a.properties.id.slice(0, 2) !== b.properties.id.slice(0, 2),
);
const INSET_ROOM = 240;
const view = (box, margin, room = 0) => {
  const [x, y] = place([box.left, box.top]);
  const [right, bottom] = place([box.right, box.bottom]);
  return [x - margin, y - margin, right - x + 2 * margin, bottom - y + 2 * margin + room];
};

const atlas = {
  view: view(land, 40, INSET_ROOM),
  seaView: view(extent(sea), 20),
  cities: Object.fromEntries(
    regions
      .filter((item) => covered.has(item.properties.id))
      .map((item) => [item.properties.id, outline(item)]),
  ),
  uncovered: regions
    .filter((item) => !covered.has(item.properties.id))
    .map(outline)
    .join(""),
  borders: provinceBorders.coordinates.map((line) => trace(line, false)).join(""),
  seaLines: sea.map(outline).join(""),
};
const missing = [...covered].filter((code) => !atlas.cities[code]);
if (missing.length) throw new Error(`Cities without geometry: ${missing}`);

const located = new Map(
  points.map((item) => [item.properties.id, place(item.geometry.coordinates)]),
);
const cities = reference.map(({ adcode, city, province, pinyin: full }) => {
  const name = city.replace(SUFFIX, "");
  const [x, y] = located.get(adcode);
  const syllables = pinyin(name, { toneType: "none", type: "array", v: true });
  const initials = syllables.map((syllable) => syllable[0]).join("");
  return {
    adcode,
    name,
    province: province.replace(/(省|市|壮族自治区|回族自治区|维吾尔自治区|自治区)$/, ""),
    pinyin: full,
    initials: full.startsWith(initials[0]) ? initials : full[0] + initials.slice(1),
    x,
    y,
  };
});

const target = new URL("../../src/shared/geo/", import.meta.url);
await writeFile(new URL("atlas.json", target), JSON.stringify(atlas));
await writeFile(
  new URL("cities.json", target),
  `[\n${cities.map((city) => JSON.stringify(city)).join(",\n")}\n]\n`,
);
