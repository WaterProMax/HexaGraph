import { expect, test } from "@playwright/test";

test("owner resumes a real timed-out run from the workstation and it completes", async ({ page, request }) => {
  const { run_id: runId } = await (await request.get("/api/e2e/restart")).json();
  const before = await (await request.get(`/api/runs/${runId}`)).json();
  expect(before.automation.status).toBe("blocked");
  expect(before.reconciliation_tasks).toEqual(["T01"]);
  const tasks = await (await request.get(`/api/runs/${runId}/tasks`)).json();
  expect(tasks[0].state).toBe("ready");
  await page.goto(`/workstation/${runId}?view=exec`);
  await page.getByRole("button", { name: "恢复执行", exact: true }).click();
  const confirm = page.getByRole("button", { name: "确认并恢复" });
  await expect(confirm).toBeDisabled();
  await expect(page.getByRole("dialog")).toContainText("T01");
  await page.getByRole("dialog").screenshot({ path: "test-results/restart/owner-confirmation.png" });
  await page.getByRole("checkbox", { name: "确认核实中断任务" }).check();
  const response = page.waitForResponse(r => r.url().endsWith(`/runs/${runId}/automation/start`) && r.request().method() === "POST");
  await confirm.click();
  const started = await response;
  expect(started.status()).toBe(200);
  expect(started.request().postDataJSON().additional_task_tokens).toEqual({});
  await expect.poll(async () => (await (await request.get(`/api/runs/${runId}`)).json()).automation.status,
    { timeout: 150000, intervals: [500, 1000] }).toBe("completed");
  const after = await (await request.get(`/api/runs/${runId}`)).json();
  expect(after.plan_hash).toBe(before.plan_hash);
  expect(after.execution_budget.limit).toBe(before.execution_budget.limit);
  const issues = await (await request.get(`/api/runs/${runId}/reworks`)).json();
  expect(issues.items[0].workflow_state).toBe("resolved");
  const detail = await (await request.get(`/api/problems/${issues.items[0].problem_id}`)).json();
  expect(detail.decisions.at(-1).actor_kind).toBe("human");
  const app = await request.get(after.automation.services[0].url);
  expect(app.status()).toBe(200);
  expect(await app.text()).toBe("automation-ok");
});
