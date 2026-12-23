import { defineConfig } from "@playwright/test";

/**
 * 真实运行严格只读核对配置。必须显式提供开关与运行 ID（缺任一直接失败，不会自动挑第一条运行）：
 *   TEST3_DESIGN_TO_DELIVERY_E2E=1 TEST3_DESIGN_TO_DELIVERY_RUN_ID=<run-id> npm run test:e2e:real
 * 默认后端端口沿用 runbook 的 127.0.0.1:8765，可用 TEST3_E2E_API_TARGET 覆盖。
 * 仅启动前端并代理同源 GET；测试拦截任何非 GET/HEAD/OPTIONS 业务请求并立即失败。
 * 严格校验新后端契约（签收、新鲜度、套件绑定、历史、七项检查），旧后端/缺字段不算通过。
 */
const webPort = Number(process.env.TEST3_E2E_WEB_PORT || 5173);
const webOrigin = `http://127.0.0.1:${webPort}`;
const apiTarget = process.env.TEST3_E2E_API_TARGET || "http://127.0.0.1:8765";

export default defineConfig({
  testDir: "./e2e",
  testMatch: "design-to-delivery.spec.ts",
  testIgnore: [],
  workers: 1,
  retries: 0,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  timeout: 120000,
  expect: { timeout: 10000 },
  outputDir: "test-results/real",
  reporter: [["list"], ["html", { outputFolder: "playwright-report/real", open: "never" }]],
  use: { baseURL: webOrigin, trace: "on-first-retry", screenshot: "only-on-failure" },
  webServer: {
    command: "npm run dev -- --host 127.0.0.1 --strictPort",
    url: webOrigin,
    reuseExistingServer: false,
    timeout: 120000,
    env: {
      TEST3_E2E_WEB_PORT: String(webPort),
      TEST3_E2E_API_TARGET: apiTarget,
      TEST3_E2E_CACHE_DIR: process.env.TEST3_E2E_CACHE_DIR || `node_modules/.vite-e2e-real-${webPort}`,
    },
  },
});
