import { readFile, writeFile } from "node:fs/promises";
import mapshaper from "mapshaper";
import { pinyin } from "pinyin-pro";
import { feature, mesh } from "topojson-client";

const SOURCE = "https://geo.datav.aliyun.com/areas_v3/bound";
const ALBERS = "+proj=aea +lat_1=25 +lat_2=47 +lat_0=36 +lon_0=105 +ellps=WGS84";
const WIDTH = 5000;
const SANSHA = "460300";
const TAIWAN = "710000";
const SEA_LINES = "100000_JD";
const UNSIMPLIFIED = new Set([TAIWAN, SANSHA, SEA_LINES]);
const UNCOVERED_REGIONS = new Set(["71", "81", "82"]);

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

const response = await fetch(`${SOURCE}/100000_full_city.json`);
if (!response.ok) throw new Error(`DataV.GeoAtlas: HTTP ${response.status}`);
const districts = await response.json();
const areas = [];
const islands = new Map();
for (const { geometry, properties } of districts.features) {
  const id = regionOf(properties.adcode);
  const item = { type: "Feature", geometry, properties: { id } };
  if (UNSIMPLIFIED.has(id)) islands.set(id, item);
  else areas.push(item);
}
for (const id of UNSIMPLIFIED) {
  if (islands.get(id)?.geometry.type !== "MultiPolygon") throw new Error(`DataV.GeoAtlas 边界异常：${id}`);
}
const taiwan = islands.get(TAIWAN).geometry;
const groups = Object.groupBy(taiwan.coordinates, ([[[lon]]]) => (lon > 123 ? "diaoyu" : "taiwan"));
const nearDiaoyu = ([lon, lat]) => lon > 123.4 && lon < 123.55 && lat > 25.7 && lat < 25.8;
if (!groups.diaoyu?.some(([ring]) => ring.some(nearDiaoyu))) {
  throw new Error("DataV.GeoAtlas 缺少钓鱼岛边界");
}
taiwan.coordinates = groups.taiwan;
islands.set("diaoyu", {
  type: "Feature",
  geometry: { type: "MultiPolygon", coordinates: groups.diaoyu },
  properties: { id: "diaoyu" },
});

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

const [topology, detailed, points] = await Promise.all([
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
  project([...islands.values()]),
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

const byId = new Map(detailed.map((item) => [item.properties.id, item]));
for (const [id, source] of islands) {
  const expected = source.geometry.coordinates.length;
  if (!expected || byId.get(id)?.geometry.coordinates.length !== expected) {
    throw new Error(`DataV.GeoAtlas 边界不完整：${id}`);
  }
}
const land = extent([...regions, ...detailed]);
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
const INSET_ROOM = 920;
const view = (box, margin, rightRoom = 0) => {
  const [x, y] = place([box.left, box.top]);
  const [right, bottom] = place([box.right, box.bottom]);
  return [x - margin, y - margin, right - x + 2 * margin + rightRoom, bottom - y + 2 * margin];
};

const atlas = {
  view: view(land, 40, INSET_ROOM),
  seaView: view(extent(detailed), 60),
  islandView: view(extent([byId.get(TAIWAN), byId.get("diaoyu")]), 20),
  cities: Object.fromEntries(
    [...regions, byId.get(SANSHA)]
      .filter((item) => covered.has(item.properties.id))
      .map((item) => [item.properties.id, outline(item)]),
  ),
  uncovered: regions
    .filter((item) => !covered.has(item.properties.id))
    .map(outline)
    .join(""),
  borders: provinceBorders.coordinates.map((line) => trace(line, false)).join(""),
  taiwan: outline(byId.get(TAIWAN)),
  diaoyu: outline(byId.get("diaoyu")),
  seaLines: outline(byId.get(SEA_LINES)),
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
