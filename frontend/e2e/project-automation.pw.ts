import { expect, test } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

test.skip(process.env.TEST3_AUTOMATION_E2E !== "1", "requires the isolated automation_http_server");

test("one approval drives the real local pipeline and exposes a healthy application", async ({ page, request }) => {
  test.setTimeout(180000);
  const api = process.env.TEST3_E2E_API_TARGET || "http://127.0.0.1:8771";
  const runs = await (await request.get(`${api}/api/runs`)).json();
  const run = runs.find((item: any) => item.idea === "HTTP service" && item.stage === "6");
  expect(run, "start the isolated automation_http_server first").toBeTruthy();
  const errors: string[] = [];
  const starts: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().endsWith("/automation/start")) starts.push(req.url());
  });
  await page.goto(`/workstation/${run.id}`);
  const panel = page.getByTestId("project-automation");
  await expect(panel.getByRole("button", { name: "批准并自动执行" })).toBeVisible({ timeout: 30000 });
  await panel.scrollIntoViewIfNeeded();
  await page.screenshot({ path: "../.tmp-shots/automation-before-desktop.png", fullPage: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "展开信息栏" }).click();
  await panel.getByRole("button", { name: "批准并自动执行" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByRole("dialog").getByText(/现有环境规划 Agent/)).toBeVisible();
  expect(starts).toHaveLength(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: "../.tmp-shots/automation-confirm-mobile.png", fullPage: true });
  await page.getByRole("button", { name: "批准并开始" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(panel.getByText("自动执行完成", { exact: true })).toBeVisible({ timeout: 120000 });
  expect(starts).toHaveLength(1);
  const link = panel.getByRole("link", { name: /打开 web/ });
  await expect(link).toBeVisible();
  const url = await link.getAttribute("href");
  expect(url).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/);
  const app = await request.get(url!);
  expect(app.ok()).toBe(true);
  expect(await app.text()).toBe("automation-ok");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: "../.tmp-shots/automation-completed-mobile.png", fullPage: true });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await panel.scrollIntoViewIfNeeded();
  await page.screenshot({ path: "../.tmp-shots/automation-completed-desktop.png", fullPage: true });
  expect(errors).toEqual([]);
});
