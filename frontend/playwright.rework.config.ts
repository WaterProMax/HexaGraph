import { defineConfig } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

/**
 * Dedicated rework closed-loop browser suite.  It owns its temp data/projects,
 * backend on 8782 and frontend on 5182; it never reuses a running dev server.
 */
export default defineConfig({
  testDir: "./e2e/rework",
  testMatch: ["**/*.pw.ts"],
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 120000,
  expect: { timeout: 20000 },
  outputDir: "test-results/rework",
  reporter: [["list"], ["html", { outputFolder: "playwright-report/rework", open: "never" }]],
  use: {
    baseURL: "http://127.0.0.1:5182",
    browserName: "chromium",
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    viewport: { width: 1440, height: 1000 },
    actionTimeout: 15000,
    trace: "on",
    screenshot: "on",
  },
  webServer: [
    {
      command: "uv run python -m tests.e2e.rework_http_server --port 8782",
      cwd: "../backend",
      url: "http://127.0.0.1:8782/api/health",
      reuseExistingServer: false,
      timeout: 90000,
    },
    {
      command: "npm run dev -- --host 127.0.0.1 --port 5182 --strictPort",
      env: { TEST3_E2E_API_TARGET: "http://127.0.0.1:8782", TEST3_E2E_WEB_PORT: "5182" },
      url: "http://127.0.0.1:5182",
      reuseExistingServer: false,
      timeout: 90000,
    },
  ],
});