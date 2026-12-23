import { expect, test } from "@playwright/test";

/**
 * Real workstation path with the standard backend entry: no simulated
 * executor, no local execution bypass, no automation lease.  The owner must
 * explicitly confirm a narrow problem/tasks/checks/budget scope before the
 * backend runs the approved check and releases the blocker.
 */
test("owner confirms scoped reverify authorization and unblocks the dependent task", async ({ page, request }) => {
  const seededResponse = await request.get("/api/e2e/phase51");
  expect(seededResponse.ok()).toBeTruthy();
  const seeded = (await seededResponse.json()) as any;
  expect(seeded.local_execution_authorized).toBe(false);
  expect(seeded.simulated).toBe(false);
  expect(seeded.automation_leases).toBe(0);
  expect(seeded.tasks.T01).toBe("done");
  expect(seeded.tasks.T02).toBe("blocked");
  expect(seeded.problems[0].state).toBe("fixing");
  expect(seeded.active_blockers.length).toBeGreaterThan(0);

  await page.goto(`/workstation/${seeded.run_id}?view=exec`);
  await expect(page.getByTestId("rework-list")).toContainText("T01 failed");
  await page.getByTestId(`rework-${seeded.problem_id}`).click();
  await expect(page.getByTestId("rework-verification-status")).toContainText("修复已完成，等待独立复验");

  // First click only checks authorization; it must not run the check or release blockers.
  await page.getByTestId("rework-start-verification").click();
  await expect(page.getByTestId("rework-verification-status")).toContainText("等待授权");
  await expect(page.getByTestId("rework-authorization-scope")).toContainText("T01");
  await expect(page.getByTestId("rework-authorization-scope")).toContainText("T01:acceptance");
  const afterPending = (await (await request.get("/api/e2e/phase51")).json()) as any;
  expect(afterPending.problems[0].state).toBe("fixing");
  expect(afterPending.tasks.T02).toBe("blocked");
  expect(afterPending.active_blockers.length).toBeGreaterThan(0);

  // Explicit owner confirmation of the narrow scope runs the real check.
  await page.getByTestId("rework-confirm-reverify-authorization").click();
  await expect(page.getByTestId("rework-verification-status")).toContainText("复验通过，已解除阻塞");
  await expect(page.getByTestId("rework-verification-history")).toContainText("passed");
  await expect(page.getByTestId("rework-verification-history")).toContainText("automation");
  await expect(page.getByTestId("rework-list")).toContainText("已解决");

  const after = (await (await request.get("/api/e2e/phase51")).json()) as any;
  expect(after.problems[0].state).toBe("resolved");
  expect(after.active_blockers).toEqual([]);
  expect(after.tasks.T02).toBe("ready");
  expect(after.rework_blocked_by.T02 || []).toEqual([]);
});
