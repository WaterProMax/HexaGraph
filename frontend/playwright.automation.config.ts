import { defineConfig } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

/**
 * Dedicated project-automation browser suite. It owns its temp scripted backend
 * (default 8771) and Vite server (default 5184); it never reuses a running dev
 * server. Ports are overridable for isolated local runs.
 */
const API_PORT = process.env.TEST3_E2E_API_PORT || "8771";
const WEB_PORT = process.env.TEST3_E2E_WEB_PORT || "5184";
const API_ORIGIN = `http://127.0.0.1:${API_PORT}`;
const WEB_ORIGIN = `http://127.0.0.1:${WEB_PORT}`;

export default defineConfig({
  testDir: "./e2e",
  testMatch: ["**/project-automation.pw.ts"],
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 240000,
  expect: { timeout: 20000 },
  outputDir: "test-results/automation",
  reporter: [["list"], ["html", { outputFolder: "playwright-report/automation", open: "never" }]],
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
      command: "uv run python -m tests.e2e.automation_http_server --port $TEST3_E2E_API_PORT",
      cwd: "../backend",
      url: `${API_ORIGIN}/api/health`,
      env: { TEST3_E2E_API_PORT: API_PORT },
      reuseExistingServer: false,
      timeout: 90000,
    },
    {
      command: "npm run dev -- --host 127.0.0.1 --strictPort",
      env: {
        TEST3_E2E_API_TARGET: API_ORIGIN,
        TEST3_E2E_WEB_PORT: WEB_PORT,
        TEST3_E2E_CACHE_DIR: `node_modules/.vite-e2e-automation-${WEB_PORT}`,
      },
      url: WEB_ORIGIN,
      reuseExistingServer: false,
      timeout: 90000,
    },
  ],
});
