import { defineConfig } from '@playwright/test';

declare const process: { env: Record<string, string | undefined> };
const webOrigin = `http://127.0.0.1:${process.env.TEST3_E2E_WEB_PORT || "5173"}`;

export default defineConfig({
  testDir: './e2e',
  testMatch: ['**/*.pw.ts', '**/*.spec.ts'],
  testIgnore: '**/integration/**',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 30000,
  outputDir: 'test-results/mock',
  reporter: [['list'], ['html', { outputFolder: 'playwright-report/mock', open: 'never' }]],
  use: { baseURL: webOrigin, browserName: 'chromium', viewport: { width: 1440, height: 1000 }, trace: 'on', screenshot: 'on' },
  webServer: { command: 'npm run dev -- --host 127.0.0.1 --strictPort', url: webOrigin, reuseExistingServer: true },
});
