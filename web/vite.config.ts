import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const [siteWide = ""] = readFileSync(new URL("public/_headers", import.meta.url), "utf8").split("\n\n");
const headers = Object.fromEntries(
  siteWide
    .split("\n")
    .slice(1)
    .map((line) => line.trim().split(/:\s+(.*)/, 2)),
);

export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@": fileURLToPath(new URL("src", import.meta.url)) } },
  build: { target: ["chrome97", "safari15.4", "firefox104"], assetsInlineLimit: 0 },
  preview: { headers },
  test: { include: ["src/**/*.test.{ts,tsx}"] },
});
