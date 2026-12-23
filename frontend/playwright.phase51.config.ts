import { defineConfig } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

const API_PORT = process.env.TEST3_E2E_API_PORT || "8785";
const WEB_PORT = process.env.TEST3_E2E_WEB_PORT || "5185";
const API_ORIGIN = `http://127.0.0.1:${API_PORT}`;
const WEB_ORIGIN = `http://127.0.0.1:${WEB_PORT}`;

export default defineConfig({
  testDir: "./e2e/phase51",
  testMatch: ["**/*.pw.ts"],
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 120000,
  expect: { timeout: 20000 },
  outputDir: "test-results/phase51",
  reporter: [["list"], ["html", { outputFolder: "playwright-report/phase51", open: "never" }]],
  use: {
    baseURL: WEB_ORIGIN,
    browserName: "chromium",
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    viewport: { width: 1440, height: 1000 },
    actionTimeout: 15000,
    trace: "on",
    screenshot: "on",
  },
  webServer: [
    {
      command: "uv run python -m tests.e2e.phase51_http_server",
      cwd: "../backend",
      url: `${API_ORIGIN}/api/health`,
      reuseExistingServer: false,
      timeout: 90000,
      env: { TEST3_E2E_API_PORT: API_PORT },
    },
    {
      command: "npm run dev -- --host 127.0.0.1 --strictPort",
      url: WEB_ORIGIN,
      reuseExistingServer: false,
      timeout: 90000,
      env: {
        TEST3_E2E_API_TARGET: API_ORIGIN,
        TEST3_E2E_WEB_PORT: WEB_PORT,
        TEST3_E2E_CACHE_DIR: `node_modules/.vite-e2e-phase51-${WEB_PORT}`,
      },
    },
  ],
});
