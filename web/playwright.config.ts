import { defineConfig, devices } from "@playwright/test";

process.env.no_proxy = process.env.NO_PROXY = "localhost";

const baseURL = "http://localhost:4173";

export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  use: { baseURL },
  projects: [
    { name: "phone", use: { ...devices["Pixel 7"], locale: "zh-CN" } },
    { name: "desktop", use: { ...devices["Desktop Chrome"], locale: "zh-CN", colorScheme: "dark" } },
  ],
  webServer: { command: "npm run preview -- --port 4173 --strictPort", url: baseURL, reuseExistingServer: true },
});
