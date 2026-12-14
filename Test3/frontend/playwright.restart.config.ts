import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e/restart", testMatch: "**/*.pw.ts", workers: 1, retries: 0,
  timeout: 180000, expect: { timeout: 20000 },
  outputDir: "test-results/restart", reporter: "list",
  use: { baseURL: "http://127.0.0.1:5183", browserName: "chromium", viewport: { width: 1440, height: 1000 }, trace: "on" },
  webServer: [
    { command: "uv run python -m tests.e2e.restart_http_server", cwd: "../backend", url: "http://127.0.0.1:8783/api/health", reuseExistingServer: false, timeout: 90000 },
    { command: "npm run dev -- --host 127.0.0.1 --port 5183 --strictPort",
      env: { TEST3_E2E_API_TARGET: "http://127.0.0.1:8783", TEST3_E2E_WEB_PORT: "5183" },
      url: "http://127.0.0.1:5183", reuseExistingServer: false, timeout: 90000 },
  ],
});
