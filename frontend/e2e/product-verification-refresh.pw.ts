import { test, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

declare const process: { env: Record<string, string | undefined> };

/**
 * Isolated browser regression (HTTP mock boundary) for phase 4 P0-A:
 * same-run refresh failure must revoke the old current pass/signoff summary,
 * expose the retained payload only as "last read", and recover on retry.
 */
test("product verification refresh failure revokes old pass and recovers on retry", async ({ page }, testInfo) => {
  const evidenceDir = process.env.PHASE4_BROWSER_EVIDENCE_DIR || testInfo.outputPath();
  fs.mkdirSync(evidenceDir, { recursive: true });
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const verificationGets: string[] = [];
  const verifyPosts: string[] = [];
  let failNextGet = false;
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });

  const run = {
    id: "verify-refresh-run", project_id: "offline-project-001", origin: "design_spec", status: "done",
    stage: "8", revision: 1, paused: false, idea: "离线验收刷新回归", plan_hash: "plan-hash-1", event_count: 0,
    read_only: false, automation: { status: "completed", phase: "external_preview" },
    gates: [
      { id: "design-gate", kind: "DESIGN基线确认", status: "approved", payload: {} },
      { id: "plan-gate", kind: "PLAN基线确认", status: "approved", payload: { plan_version: 1 } },
    ],
  };
  const checks = { build: "passed", start: "passed", probe: "passed", business: "passed", persistence: "passed", evidence: "passed", cleanup: "passed" };
  const passedView = {
    run_id: run.id, status: "passed", plan_version: 1, spec_hash: "spec-sha",
    candidate_digest: "cand-1", suite_digest: "suite-1", freshness: "current",
    freshness_reason: "与当前规格、计划、交付代码和验收套件一致", freshness_next_step: "",
    current: {
      plan_version: 1, spec_hash: "spec-sha", candidate_digest: "cand-1", suite_digest: "suite-1",
      suite_source: "run", suite_display_name: "ledger.browser.json",
    },
    checks, errors: [], round_dir: "verification/verify-refresh-run/rounds/round-1",
    signoff: { state: "signed", label: "已签收", linked: true, source: "manual", gate_id: "accept-gate" },
    suite_binding: { source: "run", display_name: "ledger.browser.json", available: true, availability: "available", error: null },
    history: [{
      run_id: run.id, round: "round-1", recorded_at: "2026-12-22T00:00:00Z", status: "passed",
      checks, errors: [], plan_version: 1, spec_hash: "spec-sha", candidate_digest: "cand-1",
      suite_digest: "suite-1", suite_display_name: "ledger.browser.json", round_dir: null,
      evidence_passed: true, source: "artifact",
    }],
    history_state: { status: "available", reason: "" },
  };

  await page.route(url => url.pathname.startsWith("/api/"), async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice(4);
    const method = req.method();
    const json = (data: unknown, status = 200) => route.fulfill({ status, json: data });
    if (method === "POST") {
      if (path === `/runs/${run.id}/product-verification`) {
        verifyPosts.push(path);
        return json({ detail: "unexpected verification POST" }, 500);
      }
      return json({ detail: `unexpected POST ${path}` }, 501);
    }
    if (method === "GET") {
      if (path === "/health") return json({ status: "ok", schedule_mode: "manual" });
      if (path === "/runs") return json([run]);
      if (path === `/runs/${run.id}`) return json(run);
      if (path === `/runs/${run.id}/artifacts`) return json({ design_input_status: "awaiting_confirmation", design_input: { title: "离线", text: "# 离线" } });
      if (path === `/runs/${run.id}/tasks`) return json([]);
      if ([`/runs/${run.id}/todos`, `/runs/${run.id}/events/history`].includes(path)) return json([]);
      if (path === `/runs/${run.id}/budget`) return json({ used: 0, limit: 1500000, per_point: 1500000, warn: false });
      if (path === `/runs/${run.id}/events`) return route.fulfill({ contentType: "text/event-stream", body: ": ping\n\n" });
      if (path === "/projects") return json([{ id: run.project_id, name: "离线项目", profile: "node" }]);
      if (path === "/bots") return json({ items: [] });
      if (path === "/project-storage") return json({ default_root: "/tmp/hexagraph-projects", path: "/tmp/hexagraph-projects", parent: "/tmp", roots: ["/tmp"], directories: [], selectable: true });
      if (path === `/projects/${run.project_id}/memberships`) return json({ items: [] });
      if (path === `/projects/${run.project_id}/discussion-sessions`) return json({ items: [] });
      if (path === `/projects/${run.project_id}/local-run`) return json({
        status: "stopped", available: true, reason: "", error: "", source: "", config: null, config_hash: "", source_hash: "",
        missing_env: [], logs: [], services: [],
      });
      if (path === `/runs/${run.id}/plan-schedule`) return json({ span: 0, tasks: [], critical_path: [] });
      if (path === `/runs/${run.id}/execution-grants`) return json({ items: [] });
      if (path === `/runs/${run.id}/reworks`) return json({ items: [], counts: {} });
      if (path === `/runs/${run.id}/defects`) return json({ items: [] });
      if (path === `/runs/${run.id}/product-verification`) {
        verificationGets.push(path);
        if (failNextGet) {
          failNextGet = false;
          return route.fulfill({ status: 503, contentType: "text/plain", body: "网络断开" });
        }
        return json(passedView);
      }
      if ([`/runs/${run.id}/trace`, `/runs/${run.id}/role-memory`].includes(path)) return json({ items: [] });
      if (path === `/runs/${run.id}/automation`) return json(run.automation);
      if (path === `/runs/${run.id}/monitor`) return json({ tasks: [] });
    }
    return json({ detail: `unexpected ${method} ${path}` }, 501);
  });

  await page.goto(`/workstation/${run.id}`);
  const product = page.getByTestId("product-verification");
  await expect(product).toBeVisible();
  await expect(product.getByText(/当前轮次产品验收通过/)).toBeVisible();
  await expect(product.getByTestId("signoff-status")).toHaveText("已签收");
  const getsBeforeRefresh = verificationGets.length;
  expect(getsBeforeRefresh).toBeGreaterThanOrEqual(1);

  failNextGet = true;
  await product.getByRole("button", { name: "刷新验收状态" }).click();
  await expect(product.getByText(/读取验收状态失败：/)).toBeVisible();
  expect(verificationGets.length).toBe(getsBeforeRefresh + 1);
  await expect(product.getByText(/当前轮次产品验收通过/)).toHaveCount(0);
  await expect(product.getByTestId("signoff-status")).not.toHaveText("已签收");
  await expect(product.getByTestId("signoff-status")).toContainText("读取失败");
  await expect(product.locator(".pv-check.is-passed")).toHaveCount(0);
  await expect(product.locator(".pv-step.is-done[data-step='product']")).toHaveCount(0);
  const details = product.locator("details.pv-disclosure");
  await details.locator("summary").click();
  await expect(product.getByTestId("stale-read-notice")).toBeVisible();
  await expect(product.getByTestId("stale-read-notice")).toContainText("上次读取结果");
  await product.scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(evidenceDir, "refresh-failure.png"), fullPage: true });

  await product.getByRole("button", { name: "重试" }).click();
  await expect(product.getByText(/当前轮次产品验收通过/)).toBeVisible();
  await expect(product.getByTestId("signoff-status")).toHaveText("已签收");
  expect(verificationGets.length).toBe(getsBeforeRefresh + 2);
  expect(verifyPosts).toEqual([]);
  await product.scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(evidenceDir, "refresh-recovery.png"), fullPage: true });
  fs.writeFileSync(path.join(evidenceDir, "refresh-regression.json"), JSON.stringify({
    verificationGets: verificationGets.length,
    initialGets: getsBeforeRefresh,
    verifyPosts: verifyPosts.length,
    failureText: "读取验收状态失败",
    recoverySignoff: "已签收",
    pageErrors,
    consoleErrors,
  }, null, 2));
  expect(pageErrors).toEqual([]);
  expect(consoleErrors.filter(text => !text.includes("status of 503"))).toEqual([]);
});
