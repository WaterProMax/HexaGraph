import { defineConfig } from '@playwright/test';

declare const process: { env: Record<string, string | undefined> };
const webPort = process.env.TEST3_E2E_WEB_PORT || "5173";
const webOrigin = `http://127.0.0.1:${webPort}`;

export default defineConfig({
  testDir: './e2e',
  testMatch: ['**/*.pw.ts', '**/*.spec.ts'],
  // Dedicated suites own servers with test-only routes: rework (8782/5182),
  // restart (8783/5183), integration (scripted backend), and the real-run
  // delivery check. The default suite must never collect cases whose services
  // it does not start.
  testIgnore: [
    '**/integration/**',
    '**/rework/**',
    '**/phase51/**',
    '**/restart/**',
    '**/project-automation.pw.ts',
    '**/design-to-delivery.spec.ts',
  ],
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 30000,
  outputDir: 'test-results/mock',
  reporter: [['list'], ['html', { outputFolder: 'playwright-report/mock', open: 'never' }]],
  use: { baseURL: webOrigin, browserName: 'chromium', viewport: { width: 1440, height: 1000 }, trace: 'on', screenshot: 'on' },
  webServer: {
    command: 'npm run dev -- --host 127.0.0.1 --strictPort',
    url: webOrigin,
    reuseExistingServer: false,
    env: {
      TEST3_E2E_WEB_PORT: webPort,
      // Mock suite is fully offline; never fall through to a dev backend on 8765.
      TEST3_E2E_API_TARGET: process.env.TEST3_E2E_API_TARGET || 'http://127.0.0.1:9',
      TEST3_E2E_CACHE_DIR: process.env.TEST3_E2E_CACHE_DIR || `node_modules/.vite-e2e-${webPort}`,
    },
  },
});
