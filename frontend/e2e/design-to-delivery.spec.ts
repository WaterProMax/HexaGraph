import { test, expect } from "@playwright/test";
import {
  PRODUCT_CHECK_KEYS,
  RealContractError,
  expectedSummaryTexts,
  requireRealVerificationEnv,
  validateStrictProductVerificationView,
} from "../src/lib/designToDeliveryRealContract";

/**
 * Strict real read-only verification (evidence level: real-readonly, new contract).
 *
 * Explicitly opt in on every invocation:
 *   TEST3_DESIGN_TO_DELIVERY_E2E=1 \
 *   TEST3_DESIGN_TO_DELIVERY_RUN_ID=<run-id> \
 *   npm run test:e2e:real
 *
 * Missing opt-in or run ID fails clearly; it never selects the first run.
 * The test only reads same-origin `/api` GET endpoints and browses the UI.
 * Any non-GET business request is blocked, recorded, and fails the test.
 * The strict contract rejects older backends that lack signoff/freshness/
 * binding/history metadata; old compatibility is not a new-contract pass.
 */
test.describe("设计交付真实运行严格只读核对", () => {
  test("显式运行的项目、规格、计划、产品验收元数据与界面一致且无写请求", async ({ page, request }) => {
    test.setTimeout(120000);
    const { runId } = requireRealVerificationEnv();

    const writes: string[] = [];
    // Block and record every write-like business API request. Only read-only
    // browser navigation is allowed; approvals/execution/verification/signoff
    // or preview-start requests can never reach the backend.
    await page.route("**/api/**", async (route) => {
      const method = route.request().method().toUpperCase();
      if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
        writes.push(`${method} ${new URL(route.request().url()).pathname}`);
        await route.abort("blockedbyclient");
        return;
      }
      await route.continue();
    });
    page.on("request", (req) => {
      if (!req.url().includes("/api/")) return;
      const method = req.method().toUpperCase();
      if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
        const entry = `${method} ${new URL(req.url()).pathname}`;
        if (!writes.includes(entry)) writes.push(entry);
      }
    });
    const assertNoWrites = () => {
      expect(writes, `只读核对期间检测到非只读业务请求：${writes.join(", ")}`).toEqual([]);
    };

    const apiGet = async <T,>(path: string): Promise<T> => {
      const response = await request.get(`/api${path}`);
      if (!response.ok()) {
        throw new Error(`读取同源 API ${path} 失败：HTTP ${response.status()} ${await response.text()}`);
      }
      return response.json() as Promise<T>;
    };

    const run = await apiGet<Record<string, any>>(`/runs/${encodeURIComponent(runId)}`);
    if (!run?.id || run.id !== runId) {
      throw new Error(`运行 ${runId} 不存在或返回 ID 不一致。`);
    }
    if (!run.project_id) {
      throw new Error(`运行 ${runId} 缺少 project_id，无法核对设计交付项目。`);
    }
    const projectsResponse = await apiGet<Record<string, any>>("/projects");
    const projects = Array.isArray(projectsResponse) ? projectsResponse : projectsResponse?.items || [];
    const project = projects.find((item: Record<string, any>) => item?.id === run.project_id);
    if (!project?.name) {
      throw new Error(`运行 ${runId} 关联的项目 ${String(run.project_id)} 不在项目列表中。`);
    }
    if (project.id !== run.project_id) {
      throw new Error("项目响应的 ID 与运行所属项目不一致。");
    }
    const artifacts = await apiGet<Record<string, any>>(`/runs/${encodeURIComponent(runId)}/artifacts`);
    const spec = artifacts?.spec || artifacts?.specification || artifacts?.approved_spec;
    const specFeatures = Array.isArray(spec?.features) ? spec.features : [];
    if (!spec || specFeatures.length === 0) {
      throw new Error(`运行 ${runId} 缺少已整理的需求规格（features 为空），无法核对规格页。`);
    }
    const tasksResponse = await apiGet<Record<string, any>>(`/runs/${encodeURIComponent(runId)}/tasks`);
    const tasks = Array.isArray(tasksResponse) ? tasksResponse : tasksResponse?.items || [];
    const planTasks = tasks.length > 0 ? tasks : Array.isArray(artifacts?.plan?.tasks) ? artifacts.plan.tasks : [];
    if (planTasks.length === 0) {
      throw new Error(`运行 ${runId} 缺少计划任务，无法核对任务计划预览。`);
    }

    const view = await apiGet<Record<string, any>>(`/runs/${encodeURIComponent(runId)}/product-verification`);
    let expectation;
    try {
      expectation = validateStrictProductVerificationView(view, run, runId);
    } catch (error) {
      if (error instanceof RealContractError) {
        throw new Error(`严格新契约校验失败（旧后端/缺字段不计为新契约通过）：${error.message}`);
      }
      throw error;
    }
    const summary = expectedSummaryTexts(view, expectation);

    await page.goto(`/workstation/${encodeURIComponent(runId)}`);
    const panel = page.getByTestId("product-verification");
    await expect(page.getByTestId("project-automation")).toBeVisible();
    await expect(panel).toBeVisible();
    await expect(page.getByText(project.name, { exact: true }).first()).toBeVisible();
    assertNoWrites();

    // 规格页来自同一运行产物。
    await page.getByTestId("workstation-tabs").getByRole("button", { name: "规格" }).click();
    const specTab = page.getByTestId("spec-tab");
    await expect(specTab).toBeVisible();
    const featureLabel = String(specFeatures[0]?.code || specFeatures[0]?.title || "");
    if (featureLabel) await expect(specTab).toContainText(featureLabel);

    // 任务页包含同源 API 返回的第一个任务。
    await page.getByTestId("workstation-tabs").getByRole("button", { name: "任务" }).click();
    const firstTask = planTasks[0];
    const taskLabel = String(firstTask?.code || firstTask?.title || "");
    if (!taskLabel) throw new Error(`运行 ${runId} 的首个计划任务缺少 code/title。`);
    await expect(page.getByTestId("task-plan-preview")).toContainText(taskLabel);
    assertNoWrites();

    // 最终签收标题与状态值独立：值只能是状态本身，不能带固定“已签收：”前缀。
    await expect(panel.getByText("最终签收", { exact: true })).toBeVisible();
    const signoff = panel.getByTestId("signoff-status");
    await expect(signoff).toHaveText(expectation.signoff.label);
    await expect(signoff).not.toContainText("已签收：");
    if (expectation.signoff.state === "unverified") {
      await expect(panel).toContainText("当前版本待核对");
    }
    if (expectation.signoff.state === "pending") {
      await expect(panel).toContainText("当前版本待签收");
    }
    assertNoWrites();

    // 七项检查逐项与 API/独立预期一致。
    for (const key of PRODUCT_CHECK_KEYS) {
      const row = panel.locator(`li[data-check="${key}"]`);
      await expect(row).toBeVisible();
      await expect(row.locator(".pv-check-state")).toHaveText(expectation.uiCheckText[key]);
    }
    await expect(panel).toContainText(summary.startupText);
    if (!expectation.showAllChecksPassed) {
      await expect(panel).not.toContainText("全部检查通过");
    } else {
      await expect(panel).toContainText("全部检查通过");
    }
    if (!expectation.showCurrentPassBanner) {
      await expect(panel).not.toContainText("当前轮次产品验收通过");
    } else {
      await expect(panel).toContainText("当前轮次产品验收通过");
    }

    // 套件安全文件名、来源与未泄露绝对路径。
    if (summary.bindingName) await expect(panel).toContainText(summary.bindingName);
    await expect(panel).toContainText(summary.bindingSource);
    if (summary.bindingName && /[/\\]/.test(summary.bindingName)) {
      throw new Error(`套件展示名疑似包含路径：${summary.bindingName}`);
    }
    if (expectation.freshness === "stale") {
      await expect(panel).toContainText("历史结果 · 已过期");
    }
    if (expectation.status === "passed" && expectation.freshness === "unknown") {
      await expect(panel).toContainText("结果版本待核对");
    }

    // 展开报告详情，核对 freshness 原因/下一步、归档与历史（同一运行）。
    await panel.locator("details.pv-disclosure summary").click();
    if (summary.freshnessReason) await expect(panel).toContainText(summary.freshnessReason);
    if (summary.freshnessNextStep) await expect(panel).toContainText(summary.freshnessNextStep);
    const historyRows = panel.locator(".pv-history ol li");
    await expect(historyRows).toHaveCount(expectation.historyCount);
    if (expectation.historyUnavailable) {
      await expect(panel.locator(".pv-history")).toContainText("历史明细不可用");
    } else if (expectation.historyCount === 0) {
      await expect(panel.locator(".pv-history")).toContainText("暂无历史轮次");
    }

    // 交付步骤中的签收步骤必须与最终签收状态一致，不把未签收/待核对混写为待签收。
    const steps = panel.getByLabel("交付阶段");
    if (await steps.count()) {
      const stepLabel: Record<string, string> = {
        unsigned: "未签收", pending: "待签收", signed: "已签收",
        rejected: "验收已拒绝", overridden: "人工覆盖", unverified: "待核对",
      };
      await expect(panel.locator('li[data-step="signoff"]')).toContainText(stepLabel[expectation.signoff.state]);
    }
    assertNoWrites();
  });
});
