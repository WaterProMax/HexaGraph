import { expect, test } from "@playwright/test";

test("historical failure inspection shows dependency diff and requires human adoption", async ({ page, request }) => {
  const seed = await (await request.get("/api/e2e/rework")).json();
  const runId = seed.recovery_run_id;
  const before = await (await request.get(`/api/runs/${runId}`)).json();
  await page.goto(`/workstation/${runId}?view=exec`);
  await page.getByRole("button", { name: "整理失败原因与退回建议" }).click();
  await expect(page.getByTestId("rework-list")).toContainText("联调提前执行");
  await expect(page.getByTestId("rework-plan-diff")).toContainText("BUSINESS");
  await expect(page.getByTestId("rework-plan-diff")).toContainText("原依赖：CORE、REPORT");
  expect((await (await request.get(`/api/runs/${runId}`)).json()).plan_hash).toBe(before.plan_hash);
  await page.getByTestId("rework-reason").fill("核对依赖差异，保留既有产物和历史消耗");
  await page.getByRole("button", { name: "生成修订计划候选" }).click();
  await expect(page.getByTestId("approve-rework-plan")).toBeVisible();
  expect((await (await request.get(`/api/runs/${runId}`)).json()).plan_hash).toBe(before.plan_hash);
  await page.getByTestId("approve-rework-plan").click();
  await expect(page.getByTestId("rework-plan-diff")).toContainText("新计划已批准");
  const after = await (await request.get(`/api/runs/${runId}`)).json();
  expect(after.plan_hash).not.toBe(before.plan_hash);
  const tasks = await (await request.get(`/api/runs/${runId}/tasks`)).json();
  const rows = Array.isArray(tasks) ? tasks : tasks.items;
  expect(rows.find((task: any) => task.code === "FIXTURE").state).toBe("done");
  await page.getByTestId("rework-plan-diff").screenshot({ path: "test-results/rework/approved-dependency-diff.png" });
});
