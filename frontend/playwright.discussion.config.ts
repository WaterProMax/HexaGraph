import { defineConfig } from '@playwright/test';

declare const process: { env: Record<string, string | undefined> };

const API_PORT = process.env.TEST3_E2E_API_PORT || '8766';
const WEB_PORT = process.env.TEST3_E2E_WEB_PORT || '5174';
const API_ORIGIN = `http://127.0.0.1:${API_PORT}`;
const WEB_ORIGIN = `http://127.0.0.1:${WEB_PORT}`;

/**
 * Real frontend + real offline backend for the multi-bot discussion flow.
 * Ports default to 8766 / 5174 and stay clear of the other integration suite
 * (8765 / 5173). Both can be moved together through TEST3_E2E_API_PORT /
 * TEST3_E2E_WEB_PORT when a local dev stack already owns the defaults.
 *
 * The list is explicit on purpose: `playwright.integration.config.ts` excludes
 * these three files, and that suite runs a different backend/fixture.
 */
export default defineConfig({
  testDir: './e2e',
  testMatch: [
    '**/integration/discussion-flow.pw.ts',
    '**/integration/discussion-human-intervention.pw.ts',
    '**/integration/role-memory-workstation.pw.ts',
  ],
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 90000,
  expect: { timeout: 15000 },
  outputDir: 'test-results/discussion',
  reporter: [['list'], ['html', { outputFolder: 'playwright-report/discussion', open: 'never' }]],
  use: {
    baseURL: WEB_ORIGIN,
    browserName: 'chromium',
    // 默认使用 Playwright 自带 Chromium（README 已要求执行 npx playwright install chromium）；
    // 如需系统浏览器，设置 PLAYWRIGHT_CHANNEL=msedge（或其它已安装通道）。
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    viewport: { width: 1440, height: 1000 },
    // 元素被遮挡时 15 秒失败并带上 call log，避免点到高度为 0 的画布时耗满测试总超时。
    actionTimeout: 15000,
    trace: 'on',
    screenshot: 'on',
  },
  webServer: [
    {
      // uv 用后端项目环境运行脚本，避免依赖裸 python（PATH 上的系统 Python 往往没有后端依赖）。
      command: 'uv run --project ../backend python e2e/discussion-server.py',
      url: `${API_ORIGIN}/api/health`,
      reuseExistingServer: process.env.HEXAGRAPH_E2E_EXTERNAL_BACKEND === '1',
      timeout: 60000,
      env: { TEST3_E2E_API_PORT: API_PORT },
    },
    {
      command: 'npm run dev -- --config vite.discussion.config.ts --host 127.0.0.1 --strictPort',
      url: WEB_ORIGIN,
      reuseExistingServer: false,
      timeout: 60000,
      env: {
        TEST3_E2E_API_TARGET: API_ORIGIN,
        TEST3_E2E_WEB_PORT: WEB_PORT,
        TEST3_E2E_CACHE_DIR: `node_modules/.vite-e2e-discussion-${WEB_PORT}`,
      },
    },
  ],
});
