import { test, expect } from '@playwright/test';

test.beforeEach(async ({ request }) => {
  const reset = await request.post('/api/e2e/reset-scripted');
  expect(reset.ok()).toBeTruthy();
});

test('scripted HTTP backend: create, approve, pause, resume and confirm termination', async ({ page, baseURL }) => {
  const trustedOrigin = new URL(baseURL || 'http://127.0.0.1:5173').origin;
  // No API response mocking here; only local browser traffic is allowed.
  await page.route('**/*', route => {
    const origin = new URL(route.request().url()).origin;
    return origin === trustedOrigin ? route.continue() : route.abort();
  });
  const errors: string[] = [];
  const terminations: string[] = [];
  page.on('pageerror', err => errors.push(err.message));
  page.on('request', req => {
    if (req.method() === 'POST' && req.url().endsWith('/terminate')) terminations.push(req.postData() || '');
  });
  await page.goto('/workstation/new');
  await page.getByRole('textbox', { name: '项目名称', exact: true }).fill('离线集成验收');
  await page.getByRole('button', { name: /^启动/ }).click();
  await expect(page).not.toHaveURL(/\/workstation\/new(?:-design)?$/);
  await expect(page).toHaveURL(/\/workstation\/[^/]+$/);
  const id = new URL(page.url()).pathname.split('/').at(-1)!;
  const approve = page.getByRole('button', { name: '批准并推进' });
  await expect(approve).toBeEnabled();
  const response = page.waitForResponse(r => /\/gates\/.*\/resolve$/.test(r.url()) && r.request().method() === 'POST');
  await approve.click();
  expect((await response).ok()).toBeTruthy();
  const runAfterApprove = await (await page.request.get(`/api/runs/${id}`)).json();
  expect(runAfterApprove.stage).toBe('1');
  await expect(page.getByTestId('run-status-line')).toContainText('等待你确认');
  await page.getByRole('button', { name: '暂停', exact: true }).click();
  await expect(page.getByTestId('run-status-line')).toContainText('运行已暂停');
  await page.getByRole('button', { name: '恢复', exact: true }).click();
  await expect(page.getByRole('button', { name: '暂停', exact: true })).toBeVisible();
  await page.screenshot({ path: test.info().outputPath('scripted-workstation.png'), fullPage: true });
  await page.goto(`/runs/${id}`);
  const button = page.getByRole('button', { name: '终止运行', exact: true });
  await expect(button).toBeEnabled();
  page.once('dialog', dialog => dialog.dismiss());
  await button.click();
  await expect(button).toBeEnabled();
  const afterCancel = await page.request.get(`/api/runs/${id}`);
  expect(afterCancel.ok()).toBeTruthy();
  expect((await afterCancel.json()).status).not.toBe('terminated');
  expect(terminations).toEqual([]);
  page.once('dialog', dialog => dialog.accept());
  await button.click();
  await expect(button).toBeDisabled();
  await expect(page.getByText(/状态 terminated/)).toBeVisible();
  expect(terminations.map(body => JSON.parse(body))).toEqual([{ confirm: true }]);
  expect(errors).toEqual([]);
});
