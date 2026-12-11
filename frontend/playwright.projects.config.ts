import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/project-repository.pw.ts",
  workers: 1,
  retries: 0,
  timeout: 60000,
  outputDir: "test-results/projects",
  reporter: [["list"]],
  use: {
    baseURL: "http://127.0.0.1:5174",
    browserName: "chromium",
    channel: "chromium",
    screenshot: "on",
    trace: "retain-on-failure",
  },
  webServer: {
    command: "npm run dev -- --host 127.0.0.1 --port 5174 --strictPort",
    url: "http://127.0.0.1:5174",
    reuseExistingServer: true,
  },
});
