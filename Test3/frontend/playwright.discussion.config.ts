import { defineConfig } from '@playwright/test';

declare const process: { env: Record<string, string | undefined> };

/**
 * Real frontend + real offline backend for the multi-bot discussion flow.
 * Ports 8766 / 5174 stay clear of the other integration suite (8765 / 5173).
 *
 * The list is explicit on purpose: `playwright.integration.config.ts` matches
 * `**\/integration/*.pw.ts`, and that suite runs a different backend/fixture on
 * 8765/5173. The specs below self-skip unless their 8766/5174 servers are up.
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
    baseURL: 'http://127.0.0.1:5174',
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
      url: 'http://127.0.0.1:8766/api/health',
      reuseExistingServer: process.env.HEXAGRAPH_E2E_EXTERNAL_BACKEND === '1',
      timeout: 60000,
    },
    {
      command: 'npm run dev -- --config vite.discussion.config.ts --host 127.0.0.1 --port 5174 --strictPort',
      url: 'http://127.0.0.1:5174',
      reuseExistingServer: false,
      timeout: 60000,
    },
  ],
});
