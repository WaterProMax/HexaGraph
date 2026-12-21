import { expect, test } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

// Real backend + real frontend integration check. It never seeds product data
// or mocks business outcomes; the run must already exist from the real design
// import flow. Set TEST3_DESIGN_TO_DELIVERY_E2E=1 and TEST3_E2E_API_TARGET.
test("design plan approval, execution authorization and product delivery are distinct", async ({ page, request }) => {
  test.skip(process.env.TEST3_DESIGN_TO_DELIVERY_E2E !== "1", "requires a real design-to-delivery run");
  test.setTimeout(180000);
  const api = process.env.TEST3_E2E_API_TARGET || "http://127.0.0.1:8771";
  const runs = await (await request.get(`${api}/api/runs`)).json();
  const run = runs.find((item: any) => item.idea && item.project_id);
  expect(run, "create a real run in the frontend first").toBeTruthy();
  await page.goto(`/workstation/${run.id}`);
  const panel = page.getByTestId("project-automation");
  await expect(panel).toBeVisible({ timeout: 30000 });
  await expect(page.getByTestId("product-verification")).toBeVisible();
  const product = page.getByTestId("product-verification");
  await expect(product.getByText(/能启动/)).toBeVisible();
  await expect(product.getByText(/业务已验证/)).toBeVisible();
  await expect(product.getByText(/证据完整/)).toBeVisible();
  await expect(product.getByText(/已签收/)).toBeVisible();
  const plan = await (await request.get(`${api}/api/runs/${run.id}/artifacts`)).json();
  if (plan.plan?.tasks?.length) {
    await expect(page.getByTestId("task-plan-preview")).toContainText(plan.plan.tasks[0].code);
  }
  if (run.gates?.some((gate: any) => gate.kind === "PLAN基线确认" && gate.status === "pending")) {
    const start = panel.getByRole("button", { name: /批准并自动执行|批准并开始|执行/ });
    if (await start.count()) {
      await start.first().click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await expect(page.getByRole("dialog").getByText(/确认后会显示处理结果/)).toBeVisible();
    }
  }
});
