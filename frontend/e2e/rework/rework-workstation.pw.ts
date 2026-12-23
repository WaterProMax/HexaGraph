import { expect, test } from "@playwright/test";

/**
 * Real frontend + isolated backend.  The fixture run is seeded by
 * `tests/e2e/rework_http_server.py`; this spec drives the product HTTP API and
 * the real workstation panels.  Model output is fixed, execution is simulated;
 * the spec does not claim real-model diagnosis accuracy.
 */
test("rework detail, decision and recovery are visible and authoritative", async ({ page, request }) => {
  const seeded = await request.get("/api/e2e/rework");
  expect(seeded.ok()).toBeTruthy();
  const { run_id: runId } = (await seeded.json()) as { run_id: string };

  const reported = await request.post(`/api/runs/${runId}/problems`, {
    headers: { "X-Bot-Id": "e2e-reviewer" },
    data: {
      kind: "implementation_defect",
      detail: "端到端：T-01 与 C-02 不一致",
      task_code: "T-01",
      source_refs: [{ kind: "task", id: "T-01" }],
      evidence_refs: ["file://e2e.log"],
      signature: "e2e-browser-sig",
    },
  });
  expect(reported.status()).toBe(201);
  const problemId = (await reported.json()).problem.problem_id as string;

  const diagnosed = await request.post(`/api/problems/${problemId}/diagnoses`, {
    headers: { "X-Bot-Id": "e2e-reviewer" },
    data: {
      candidate_kind: "implementation_defect",
      target_candidates: [{ kind: "task", id: "T-01" }],
      facts: ["integration check failed"],
    },
  });
  expect(diagnosed.status()).toBe(201);

  await page.goto(`/workstation/${runId}?view=exec`);
  const list = page.getByTestId("rework-list");
  await expect(list).toContainText("端到端：T-01 与 C-02 不一致");
  await page.getByTestId(`rework-${problemId}`).click();
  await expect(page.getByTestId("rework-detail")).toContainText("T-01 与 C-02 不一致");
  await expect(page.getByTestId("rework-decision")).toBeVisible();

  // A Bot may not decide; this is enforced by the backend, not just the UI.
  const denied = await request.post(`/api/problems/${problemId}/decisions`, {
    headers: { "X-Bot-Id": "e2e-reviewer" },
    data: { decision: "approve", reason: "bot", expected_revision: 1 },
  });
  expect(denied.status()).toBe(403);

  await page.getByTestId("rework-reason").fill("端到端同基线修复");
  await page.getByRole("button", { name: "批准路线", exact: true }).click();
  await expect(page.getByTestId("rework-execute")).toBeEnabled();
  await page.getByTestId("rework-execute").click();
  await expect(list).toContainText("修复中");
  await expect(page.getByTestId("rework-verification-status")).toContainText("修复已完成，等待独立复验");
  await expect(page.getByTestId("rework-start-verification")).toBeEnabled();
  await page.getByTestId("rework-start-verification").click();
  await expect(page.getByTestId("rework-verification-status")).toContainText("复验通过，已解除阻塞");
  await expect(page.getByTestId("rework-verification-history")).toContainText("passed");
  await expect(list).toContainText("已解决");

  // The user action above submits intent only; the backend independently ran
  // the approved check and produced the verification record.
  const detail = await request.get(`/api/problems/${problemId}`);
  const body = (await detail.json()) as any;
  expect(body.verifications[body.verifications.length - 1].result).toBe("passed");
  expect(body.verifications[body.verifications.length - 1].reviewer_kind).toBe("automation");
});