import { readdirSync, readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

const BUDGETS_KB = { initial: 110, total: 210 };
const dist = new URL("../dist/", import.meta.url);
const html = readFileSync(new URL("index.html", dist), "utf8");
const sizes = readdirSync(new URL("assets/", dist)).map((name) => ({
  initial: html.includes(name),
  kb: gzipSync(readFileSync(new URL(`assets/${name}`, dist))).length / 1024,
}));
const sum = (items) => items.reduce((total, { kb }) => total + kb, 0);
const actual = { initial: sum(sizes.filter((item) => item.initial)), total: sum(sizes) };
for (const [name, limit] of Object.entries(BUDGETS_KB)) {
  console.log(`${name}: ${actual[name].toFixed(1)} / ${limit} KB gzip`);
  if (actual[name] > limit) process.exitCode = 1;
}
