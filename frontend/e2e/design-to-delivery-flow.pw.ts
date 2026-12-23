import { test, expect } from "@playwright/test";

/**
 * Mandatory isolated UI contract test (evidence level: HTTP mock).
 * Real React pages, API client and query cache run against a stateful mock at
 * the HTTP boundary. It never claims to be a real browser product acceptance.
 * The separate real-backend check lives in design-to-delivery.spec.ts and is
 * explicitly read-only.
 */
test("design delivery: plan approval, execution authorization, failed verification rework and signoff stay separate", async ({ page }) => {
  test.setTimeout(120000);
  const writes: { path: string; body: any }[] = [];
  const pageErrors: string[] = [];
  page.on("pageerror", error => {
    pageErrors.push(error.message);
    console.error("PAGEERROR", error.message);
  });
  page.on("console", message => {
    if (message.type() === "error") console.error("CONSOLE", message.text());
  });

  const task = { code: "T-01", title: "实现空位查询", state: "done", card: { code: "T-01", title: "实现空位查询", sources: ["F-01"], write_set: ["src/app.py"], acceptance: [] } };
  const artifacts: any = {
    design_input_status: "awaiting_confirmation",
    design_input: { title: "自习室空位", text: "# 自习室空位\n查询空位", source: { kind: "text" } },
    design: { title: "自习室空位", pages: [] },
    spec: { title: "自习室空位", features: [{ code: "F-01", title: "查询空位", priority: "P0", kind: "功能" }], nonfunc: [] },
  };
  let run: any = {
    id: "delivery-run-1", project_id: "offline-project-001", origin: "design_spec", status: "waiting",
    stage: "5", revision: 1, paused: false, idea: "设计交付：自习室空位", plan_hash: "plan-hash-1", event_count: 0,
    gates: [{ id: "design-gate", kind: "DESIGN基线确认", status: "pending", payload: {} }], read_only: false,
  };
  let productReport: any = { status: "unrun", checks: { build: "unrun", start: "unrun", probe: "unrun", business: "unrun", persistence: "unrun", evidence: "unrun", cleanup: "unrun" } };
  const signoffFor = (reportStatus: string) => {
    const gate = [...run.gates].reverse().find((item: any) => item.kind === "验收确认");
    if (!gate) return { state: "unsigned", label: "未签收", linked: false };
    if (gate.status === "pending") return { state: "pending", label: "待签收", linked: true, gate_id: gate.id };
    if (gate.status === "approved" && gate.payload?.pass) return { state: "signed", label: "已签收", linked: true, gate_id: gate.id, source: "manual" };
    return { state: "unverified", label: "待核对", linked: false };
  };
  const verificationView = () => {
    const hasReport = productReport.status === "passed" || productReport.status === "failed";
    return {
      ...productReport,
      signoff: signoffFor(productReport.status),
      freshness: hasReport ? "current" : "unknown",
      freshness_reason: hasReport ? "与当前规格、计划、交付代码和验收套件一致" : "尚未运行产品验收",
      freshness_next_step: hasReport ? "无需重新运行；版本变化后重新验收" : "获得执行授权后显式运行产品验收",
      current: {
        plan_version: 1, spec_hash: "spec-sha", candidate_digest: "cand-1", suite_digest: "suite-1",
        suite_source: "run", suite_display_name: "todo.browser.json",
      },
      suite_binding: productReport.status === "unrun"
        ? { source: "none", display_name: null, available: false, availability: "none", error: null }
        : { source: "run", display_name: "todo.browser.json", available: true, availability: "available", error: null },
      history: verifyCalls > 0 ? [{
        run_id: run.id, round: `round-${verifyCalls}`, recorded_at: "2026-12-21T00:00:00Z", status: productReport.status,
        checks: productReport.checks, errors: productReport.errors.slice(0, 4), plan_version: 1, spec_hash: "spec-sha",
        candidate_digest: "cand-1", suite_digest: "suite-1", suite_display_name: "todo.browser.json", round_dir: null,
        evidence_passed: true, source: "artifact",
      }] : [],
      history_state: verifyCalls > 0
        ? { status: "available", reason: "" }
        : { status: "empty", reason: "尚无已归档的验收轮次" },
    };
  };
  let verifyCalls = 0;
  const reworks: any[] = [];
  const passedReport = {
    run_id: run.id, spec_hash: "spec-sha", plan_version: 1, status: "passed",
    checks: { build: "passed", start: "passed", probe: "passed", business: "passed", persistence: "passed", evidence: "passed", cleanup: "passed" },
    errors: [], round_dir: "verification/delivery-run-1/rounds/round-2", candidate_digest: "cand-1", suite_digest: "suite-1",
  };
  const failedReport = {
    ...passedReport, status: "failed", checks: { ...passedReport.checks, business: "failed" },
    errors: ["业务断言失败：第一项验收断言未通过"], round_dir: "verification/delivery-run-1/rounds/round-1",
  };

  await page.route(url => url.pathname.startsWith("/api/"), async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice(4);
    const method = req.method();
    const json = (data: unknown, status = 200) => route.fulfill({ status, json: data });
    if (method === "POST") {
      const body = req.postData() ? req.postDataJSON() : null;
      writes.push({ path, body });
      if (path === "/projects/offline-project-001/design-runs") {
        return json({ run_id: run.id, project_id: run.project_id, status: "importing" });
      }
      if (path === "/gates/design-gate/resolve") {
        run = { ...run, revision: run.revision + 1, stage: "6", gates: [
          { ...run.gates[0], status: "approved" },
          { id: "plan-gate", kind: "PLAN基线确认", status: "pending", payload: { plan_version: 1 } },
        ] };
        artifacts.plan = { tasks: [{ code: "T-01", title: "实现空位查询", depends_on: [], write_set: ["src/app.py"], acceptance: [] }] };
        return json({ status: "need_human", stage: "6" });
      }
      if (path === "/gates/plan-gate/resolve") {
        run = { ...run, revision: run.revision + 1, stage: "7", gates: run.gates.map((g: any) => g.id === "plan-gate" ? { ...g, status: "approved" } : g) };
        artifacts.plan_approval_version = 1;
        return json({ status: "executing", stage: "7" });
      }
      if (path === "/runs/delivery-run-1/automation/start") {
        run = { ...run, revision: run.revision + 1, stage: "8", status: "waiting",
          automation: { status: "completed", phase: "external_preview", plan_hash: "plan-hash-1", approved_at: 1 } };
        return json({ run_id: run.id, automation: run.automation, executed: false });
      }
      if (path === "/runs/delivery-run-1/product-verification") {
        verifyCalls += 1;
        expect(body?.confirm_browser_verification).toBe(true);
        productReport = verifyCalls === 1 ? failedReport : passedReport;
        if (verifyCalls === 1) {
          reworks.push({ problem_id: "rework-1", workflow_state: "needs_decision", title: "业务断言失败：第一项验收断言未通过", detail: "第一项验收断言未通过", source_refs: [{ kind: "run", id: run.id }] });
        }
        return json(verificationView());
      }
      if (path === "/runs/delivery-run-1/accept") {
        run = { ...run, revision: run.revision + 1, status: "waiting", gates: [
          ...run.gates, { id: "accept-gate", kind: "验收确认", status: "pending", payload: { pass: true, report: { features: [], nonfunc: [] } } },
        ] };
        return json({ status: "need_human", gate: run.gates.at(-1), stage: "8" });
      }
      return json({ detail: `unexpected POST ${path}` }, 501);
    }
    if (method === "GET") {
      if (path === "/health") return json({ status: "ok", schedule_mode: "manual" });
      if (path === "/runs") return json([run]);
      if (path === `/runs/${run.id}`) return json(run);
      if (path === `/runs/${run.id}/artifacts`) return json(artifacts);
      if (path === `/runs/${run.id}/tasks`) return json(artifacts.plan ? [task] : []);
      if ([`/runs/${run.id}/todos`, `/runs/${run.id}/events/history`].includes(path)) return json([]);
      if (path === `/runs/${run.id}/budget`) return json({ used: 0, limit: 1500000, per_point: 1500000, warn: false });
      if (path === `/runs/${run.id}/events`) return route.fulfill({ contentType: "text/event-stream", body: ": ping\n\n" });
      if (path === "/projects") return json([{ id: run.project_id, name: "自习室空位", profile: "python-pytest" }]);
      if (path === "/bots") return json({ items: [] });
      if (path === "/project-storage") return json({ default_root: "/tmp/hexagraph-projects", path: "/tmp/hexagraph-projects", parent: "/tmp", roots: ["/tmp"], directories: [], selectable: true });
      if (path === `/projects/${run.project_id}/memberships`) return json({ items: [] });
      if (path === `/projects/${run.project_id}/discussion-sessions`) return json({ items: [] });
      if (path === `/projects/${run.project_id}/local-run`) return json({
        status: "running", available: true, reason: "", error: "", source: "", config: null, config_hash: "", source_hash: "",
        missing_env: [], logs: [], services: [{ name: "web", runtime: "node", url: "http://127.0.0.1:4321", port: 4321, status: "running" }],
      });
      if (path === `/runs/${run.id}/plan-schedule`) return json({ span: 1, tasks: [], critical_path: [] });
      if (path === `/runs/${run.id}/execution-grants`) return json({ items: [] });
      if (path === `/runs/${run.id}/reworks`) return json({ items: reworks, counts: {} });
      if (path === `/runs/${run.id}/defects`) return json({ items: [] });
      if (path === `/runs/${run.id}/product-verification`) return json(verificationView());
      if ([`/runs/${run.id}/trace`, `/runs/${run.id}/role-memory`].includes(path)) return json({ items: [] });
      if (path === `/runs/${run.id}/automation`) return json(run.automation || { status: "idle" });
      if (path === `/runs/${run.id}/monitor`) return json({ tasks: [] });
      return json({});
    }
    return json({ detail: `unexpected ${method} ${path}` }, 501);
  });

  await page.goto("/workstation/new-design?projectId=offline-project-001");
  await expect(page.getByTestId("design-spec-input")).toBeVisible();
  await page.getByLabel("项目名称").fill("自习室空位");
  await page.getByLabel("设计规格标题").fill("自习室空位查询");
  await page.getByLabel("设计规格原文").fill("# 自习室空位\n查询空位");
  await page.getByRole("button", { name: "整理并检查" }).click();

  await expect(page).toHaveURL(/\/workstation\/delivery-run-1$/);
  await expect(page.getByRole("heading", { name: /DESIGN基线确认/ })).toBeVisible();
  await expect(page.getByTestId("design-spec-preview")).toContainText("F-01");
  await page.getByRole("button", { name: "批准并推进" }).click();

  // DESIGN confirmation advances to PLAN review, not execution.
  await expect(page.getByRole("heading", { name: /PLAN基线确认/ })).toBeVisible();
  await page.getByRole("button", { name: "任务" }).click();
  await expect(page.getByTestId("task-plan-preview")).toContainText("T-01");
  const automationBeforePlan = writes.filter(item => item.path.endsWith("/automation/start")).length;
  expect(automationBeforePlan).toBe(0);
  await page.getByRole("button", { name: "确认计划" }).click();
  await expect(page.getByRole("heading", { name: /PLAN基线确认/ })).toBeHidden();

  // PLAN approval alone never dispatches; execution needs a separate confirmation.
  await expect(page.getByRole("button", { name: "授权并开始本机执行" })).toBeVisible();
  expect(writes.filter(item => item.path.endsWith("/automation/start")).length).toBe(0);
  await page.getByRole("button", { name: "授权并开始本机执行" }).click();
  await expect(page.getByRole("dialog", { name: "批准并自动执行" })).toBeVisible();
  expect(writes.filter(item => item.path.endsWith("/automation/start")).length).toBe(0);
  await page.getByRole("button", { name: "批准并开始" }).click();
  await expect.poll(() => writes.filter(item => item.path.endsWith("/automation/start")).length).toBe(1);

  const panel = page.getByTestId("project-automation");
  await expect(panel).toContainText("自动执行完成");
  await expect(panel.getByRole("link", { name: /打开 web/ })).toHaveAttribute("href", "http://127.0.0.1:4321");
  const product = page.getByTestId("product-verification");

  // Failed verification produces a visible failure and a rework entry; it never counts as signed.
  await product.getByLabel("外部浏览器验收套件路径").fill("/outside/todo.browser.json");
  await product.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }).click();
  const confirmVerification = async () => {
    const dialog = page.getByRole("dialog", { name: "确认运行产品验收" });
    await expect(dialog).toBeVisible();
    expect(verifyCalls).toBe(0 + writes.filter(item => item.path === "/runs/delivery-run-1/product-verification").length);
    await dialog.getByRole("checkbox").check();
    await dialog.getByRole("button", { name: "开始产品验收" }).click();
  };
  await confirmVerification();
  await expect(product.getByText("业务断言失败：第一项验收断言未通过")).toBeVisible();
  await expect(product.getByTestId("signoff-status")).toHaveText("未签收");
  const tabs = page.getByTestId("workstation-tabs");
  await tabs.getByRole("button", { name: "执行" }).click();
  await page.reload();
  await expect(page.getByTestId("rework-list")).toContainText("业务断言失败：第一项验收断言未通过");

  // A passing verification is still only a verification result, not signoff.
  await tabs.getByRole("button", { name: "流程图" }).click();
  await expect(product.getByText("todo.browser.json", { exact: true })).toBeVisible();
  await expect(product.getByLabel("外部浏览器验收套件路径")).toHaveCount(0);
  await product.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }).click();
  const secondDialog = page.getByRole("dialog", { name: "确认运行产品验收" });
  await secondDialog.getByRole("checkbox").check();
  await secondDialog.getByRole("button", { name: "开始产品验收" }).click();
  await expect.poll(() => verifyCalls).toBe(2);
  await expect(product).toContainText("重启持久化");
  await expect(product.getByTestId("signoff-status")).toHaveText("未签收");

  // Generating the acceptance request creates a pending signoff gate: still not signed.
  await page.getByRole("button", { name: "生成验收报告" }).click();
  await expect(page.getByRole("heading", { name: /验收确认/ })).toBeVisible();
  await expect(product.getByTestId("signoff-status")).toHaveText("待签收");
  expect(writes.filter(item => item.path === "/runs/delivery-run-1/accept").length).toBe(1);
  expect(writes.filter(item => item.path.endsWith("/automation/start")).length).toBe(1);
  expect(pageErrors).toEqual([]);
});
