import { expect, test, type APIRequestContext } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

/**
 * Idea → group chat → approval → reject → second session → approve.
 *
 * Real React pages and the real API client talk to the dedicated scripted backend
 * (default 8766, fixture `discussion-e2e`, temporary data dir). No API mock: the
 * only intercepted traffic is non-local, which is aborted so the case stays offline.
 */

const API_PORT = process.env.TEST3_E2E_API_PORT || "8766";
const WEB_PORT = process.env.TEST3_E2E_WEB_PORT || "5174";
const API = `http://127.0.0.1:${API_PORT}/api`;
const FRONTEND = `http://127.0.0.1:${WEB_PORT}`;
const IDEA = "做一个能按楼层查看自习室剩余座位并允许到场学生上报的小程序。";
const REJECT_COMMENT = "请补充座位数据的过期规则，并写进验收标准。";
const SUPPLEMENT = "第一版以学生手动上报为准，暂不接入门禁。";

async function createBot(
  request: APIRequestContext,
  displayName: string,
  slot: "flagship" | "coder",
  roleTemplate = slot === "flagship" ? "leader" : "pm",
): Promise<string> {
  const response = await request.post(`${API}/bots`, {
    data: {
      display_name: displayName,
      role_template: roleTemplate,
      provider_ref: "dashscope",
      model: slot === "flagship" ? "qwen-max" : "qwen-plus",
      slot,
      secret_ref: "DASHSCOPE_API_KEY",
    },
  });
  expect(response.status(), await response.text()).toBe(201);
  return (await response.json()).bot_id;
}

async function createProject(request: APIRequestContext, name: string): Promise<string> {
  const response = await request.post(`${API}/projects`, { data: { name, profile: "python-pytest" } });
  expect(response.status()).toBe(200);
  return (await response.json()).id;
}

async function addMember(
  request: APIRequestContext,
  projectId: string,
  botId: string,
  isLeader: boolean,
): Promise<void> {
  const response = await request.post(`${API}/projects/${projectId}/memberships`, {
    data: { bot_id: botId, role_in_project: isLeader ? "lead" : "dev", is_leader: isLeader },
  });
  expect(response.status(), await response.text()).toBe(201);
}

test("project chat: reject, supplement, approve, and inspect the Leader plan", async ({ page, request }) => {
  // 调度闭包会用真实子进程完整执行 4 个任务（编码+验收+评审+合并），需数分钟。
  test.setTimeout(900000);
  const health = await request.get(`${API}/health`).catch(() => null);
  const frontend = await request.get(FRONTEND).catch(() => null);
  expect(health?.ok(), `discussion backend not ready at ${API}/health`).toBeTruthy();
  expect(frontend?.ok(), `discussion frontend not ready at ${FRONTEND}`).toBeTruthy();

  await page.route("**/*", (route) => {
    const origin = new URL(route.request().url()).origin;
    return origin === FRONTEND ? route.continue() : route.abort();
  });
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const unique = `${Date.now().toString(36)}${Math.floor(Math.random() * 1e4).toString(36)}`;

  const leaderId = await createBot(request, `Zeng-${unique}`, "flagship");
  const memberId = await createBot(request, `Liang-${unique}`, "coder");
  // planning_v2 requires independent product + technical reviewers on the project.
  // Keep this Bot out of the two-person discussion and add it just before PLAN.
  const technicalId = await createBot(request, `Wei-${unique}`, "coder", "backend");
  const projectId = await createProject(request, "自习室空位查询小程序");
  await addMember(request, projectId, leaderId, true);
  await addMember(request, projectId, memberId, false);

  await page.goto(`/projects/${projectId}`);
  await expect(page.getByTestId("disc-view")).toHaveAttribute("data-stage", "idea");
  const idea = page.getByLabel("一句话想法");
  await expect(idea).toBeVisible();

  // 1. One-line idea → clarify → inspect and adopt the scope before any Bot proposal.
  await idea.fill(IDEA);
  const start = page.getByRole("button", { name: "生成需求范围" });
  await expect(start).toBeEnabled();
  await page.screenshot({ path: test.info().outputPath("discussion-00-composer.png"), fullPage: true });
  await start.click();
  const firstAdopt = page.getByTestId("disc-adopt-scope");
  await expect(firstAdopt).toBeEnabled({ timeout: 30000 });
  await expect(page.getByTestId("disc-scope-panel")).toContainText("R-001");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByTestId("disc-scope-panel")).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("discussion-00-scope-1280.png"), fullPage: true });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await firstAdopt.click();

  // 2. Chat scrolls with system + proposal messages (blind round already unsealed).
  const chat = page.getByTestId("disc-chat");
  await expect(chat).toBeVisible();
  await expect(chat.getByTestId("disc-bubble-user").first()).toContainText(IDEA);
  await expect(chat).toContainText("第 1 轮讨论开始");
  await expect(chat.getByTestId("disc-bubble-proposal").first()).toContainText("提交了方案");
  await expect(chat.getByTestId("disc-bubble-proposal")).toHaveCount(2);

  // The two-column discussion layout must not overflow horizontally at any rail width.
  for (const width of [1600, 1280, 1024, 768]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await page.getByTestId("disc-layout").evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  }
  await page.screenshot({ path: test.info().outputPath("discussion-00-768.png"), fullPage: true });
  await page.setViewportSize({ width: 1440, height: 1000 });

  // 3. Approval banner + auto-opened dialog with the synthesized spec.
  const banner = page.getByTestId("disc-approval-banner");
  await expect(banner).toContainText("需求规格待你审批");
  const dialog = page.getByTestId("disc-approval-dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("heading", { name: "需求规格待你审批" })).toBeVisible();
  await expect(dialog).toContainText("自习座位查看工具");
  await expect(dialog.getByText("硬门槛 3/3")).toBeVisible();
  const scoreFold = dialog.locator("details").filter({ hasText: "评分汇总" });
  await scoreFold.locator("summary").click();
  const scoreTable = scoreFold.getByRole("table");
  await expect(scoreTable).toContainText(`Zeng-${unique}`);
  await expect(scoreTable).toContainText(`Liang-${unique}`);
  await expect(scoreTable.locator("tbody td.disc-score-author")).toHaveCount(2);
  await page.screenshot({ path: test.info().outputPath("discussion-01-approval.png"), fullPage: true });

  // Close is not a decision: the banner stays, and a reload restores everything from the server.
  await dialog.getByRole("button", { name: "关闭" }).click();
  await expect(dialog).toBeHidden();
  await expect(banner).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("disc-approval-banner")).toBeVisible();
  await expect(page.getByTestId("disc-approval-dialog")).toBeVisible();

  // 4. Reject: the comment is required, then a second session starts automatically.
  await dialog.getByRole("button", { name: "打回重新讨论" }).click();
  const confirmReject = dialog.getByRole("button", { name: "确认打回并重新讨论" });
  await expect(confirmReject).toBeDisabled();
  await dialog.getByLabel("打回意见").fill(REJECT_COMMENT);
  await expect(confirmReject).toBeEnabled();
  const created = page.waitForResponse(
    (response) =>
      response.request().method() === "POST" &&
      new URL(response.url()).pathname === `/api/projects/${projectId}/discussion-sessions`,
  );
  await confirmReject.click();
  const secondSession = await (await created).json();
  expect(secondSession.previous_session_id).toBeTruthy();
  const secondAdopt = page.getByTestId("disc-adopt-scope");
  await expect(secondAdopt).toBeEnabled({ timeout: 30000 });
  await expect(page.getByTestId("disc-scope-panel")).toContainText(REJECT_COMMENT);
  await secondAdopt.click();

  // 5. Timeline keeps both sessions with the user's comment as a divider.
  await expect(chat.getByTestId("disc-divider").last()).toContainText(
    `第 2 次讨论 · 你的意见：${REJECT_COMMENT}`,
  );
  await expect(banner).toBeVisible();
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("自习座位查看工具");
  await expect(dialog).toContainText(REJECT_COMMENT);
  await expect(dialog).toContainText("座位数据超过 30 分钟未更新");
  await page.screenshot({ path: test.info().outputPath("discussion-02-second-approval.png"), fullPage: true });

  // 6. Supplement in the same conversation from the pending approval state.
  const leaderHeaders = { "X-Bot-Id": leaderId };
  const premature = await request.post(`${API}/discussion-sessions/${secondSession.session_id}/plan`, {
    headers: leaderHeaders,
  });
  expect(premature.status()).toBe(409);
  await dialog.getByRole("button", { name: "关闭" }).click();
  // 待审批阶段已经存在 decision package：F4 起“暂停”必然无效（后端返回未变更的
  // 200），UI 也不再渲染暂停/继续，因此这里不再断言暂停→继续。讨论控制的暂停/
  // 恢复链路由 DiscussionView.test.tsx 覆盖；此处保留补充需求流程。
  await page.getByLabel("补充信息", { exact: true }).fill(SUPPLEMENT);
  expect(await page.getByTestId("disc-layout").evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  await page.screenshot({ path: test.info().outputPath("discussion-02-chat.png"), fullPage: true });
  await page.getByRole("button", { name: "发送补充" }).click();
  const thirdAdopt = page.getByTestId("disc-adopt-scope");
  await expect(thirdAdopt).toBeEnabled({ timeout: 30000 });
  await expect(thirdAdopt).toHaveText("采用 v2 并开始讨论");
  await expect(page.getByTestId("disc-scope-panel")).toContainText("X-001");
  await thirdAdopt.click();
  // The scope stage replaces the chat while the user reviews the revision;
  // after adoption the original supplement is still in the timeline.
  await expect(chat.getByTestId("disc-bubble-user").last()).toContainText(SUPPLEMENT);
  await expect(dialog).toBeVisible();

  // 7. Approval enters the design stage (第 5 步): architect + dual review,
  //    then the human approves the DESIGN baseline before task splitting.
  await dialog.getByRole("button", { name: "通过，进入设计规格" }).click();
  await expect(dialog).toBeHidden();
  await expect(banner).toBeHidden();
  const designProcess = page.getByTestId("disc-design-workspace");
  await expect(designProcess).toBeVisible();
  await expect(designProcess.getByRole("list", { name: "设计生成步骤" })).toContainText("Leader 整理 SPEC");
  await expect(designProcess.getByRole("list", { name: "设计生成步骤" })).toContainText("架构师生成设计");
  await expect(designProcess.getByRole("list", { name: "设计生成步骤" })).toContainText("程序检查");
  await expect(designProcess).toContainText("架构评审 · 5 分");
  await expect(designProcess).toContainText("质量评审 · 5 分");
  const designPanel = page.getByTestId("disc-design-review");
  await expect(designPanel).toBeVisible();
  await expect(designPanel).toContainText("设计规格待你确认");
  await expect(designPanel).toContainText("座位查询界面");
  await expect(designPanel).toContainText("模块 3 个 · 接口 2 个");
  await page.screenshot({ path: test.info().outputPath("discussion-03-design.png"), fullPage: true });
  // DESIGN 未确认前 /plan 被服务端拒绝（design_not_approved）。
  const sessionsNow = await request.get(`${API}/projects/${projectId}/discussion-sessions`, {
    headers: leaderHeaders,
  });
  const approvedSession = (await sessionsNow.json()).items.at(-1);
  const prematurePlan = await request.post(`${API}/discussion-sessions/${approvedSession.session_id}/plan`, {
    headers: leaderHeaders,
  });
  expect(prematurePlan.status()).toBe(409);
  expect((await prematurePlan.json()).error_category).toBe("design_not_approved");
  // PLAN validation resolves the technical reviewer from current project members.
  await addMember(request, projectId, technicalId, false);
  await designPanel.getByRole("button", { name: "批准设计基线" }).click();
  const summary = page.getByTestId("disc-spec-summary");
  await expect(summary).toBeVisible();
  const planLink = summary.getByRole("link", { name: "查看任务编排" });
  await expect(planLink).toBeVisible();
  const firstProposal = chat.getByTestId("disc-bubble-proposal").first();
  await firstProposal.getByRole("button", { name: "展开方案" }).click();
  await expect(firstProposal).toContainText("目标用户与痛点");
  await expect(firstProposal).not.toContainText("正文加载失败");
  // HEAD 63e3608 起方案正文改为居中弹窗：读完关闭，后续按钮才可点击。
  await page.getByTestId("disc-proposal-mask").click({ position: { x: 6, y: 6 } });
  await expect(page.getByTestId("disc-proposal-mask")).toHaveCount(0);
  const runId = (await planLink.getAttribute("href"))?.split("/").pop();
  expect(runId).toBeTruthy();
  await expect(page.getByRole("button", { name: "查看需求规格" })).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("discussion-03-approved.png"), fullPage: true });

  await page.getByRole("button", { name: "查看需求规格" }).click();
  const spec = page.getByTestId("disc-spec-dialog");
  await expect(spec).toBeVisible();
  await expect(spec.getByTestId("disc-spec-current")).toContainText("自习座位查看工具");
  const history = spec.getByTestId("disc-spec-history");
  await expect(history).toContainText("已批准");
  await expect(history).toContainText("已打回");
  await page.screenshot({ path: test.info().outputPath("discussion-04-spec-viewer.png"), fullPage: true });

  // Reject creates a second session; a later supplement revises that session's
  // scope instead of creating a third one.  The original requirement stays
  // immutable and the user's supplement lives on the adopted scope version.
  const sessions = await request.get(`${API}/projects/${projectId}/discussion-sessions`, {
    headers: { "X-Bot-Id": leaderId },
  });
  const items: Array<{
    session_id: string;
    status: string;
    previous_session_id: string | null;
    requirement_text: string;
    adopted_scope_version: number | null;
    requirement_scope: { supplements: Array<{ text: string }> } | null;
    decision_package: { body_md: string } | null;
  }> = (await sessions.json()).items;
  expect(items).toHaveLength(2);
  expect(items[0].status).toBe("rejected");
  expect(items[0].session_id).toBe(secondSession.previous_session_id);
  expect(items[0].decision_package?.body_md).toContain("自习座位查看工具");
  expect(items[1].status).toBe("approved");
  expect(items[1].session_id).toBe(secondSession.session_id);
  expect(items[1].previous_session_id).toBe(secondSession.previous_session_id);
  expect(items[1].requirement_text).toBe(IDEA);
  expect(items[1].adopted_scope_version).toBe(2);
  expect(items[1].requirement_scope?.supplements.map((item) => item.text)).toContain(SUPPLEMENT);
  expect(items[1].decision_package?.body_md).toContain("座位数据超过 30 分钟未更新");
  expect(items[0].decision_package?.body_md).not.toBe(items[1].decision_package?.body_md);
  const repeated = await request.post(`${API}/discussion-sessions/${items[1].session_id}/plan`, {
    headers: leaderHeaders,
  });
  expect(await repeated.json()).toEqual({ run_id: runId });
  const artifactResponse = await request.get(`${API}/runs/${runId}/artifacts`);
  const artifacts = await artifactResponse.json();
  expect(artifacts.plan.tasks[1].depends_on).toEqual(["T-01"]);
  const beforeApproval = await request.get(`${API}/runs/${runId}/tasks`);
  expect(await beforeApproval.json()).toEqual([]);
  await spec.getByRole("button", { name: "关闭" }).click();
  // v3：讨论页不再有「查看架构图」；设计规格在本页弹窗回看，不跳工作台。
  await expect(summary.getByRole("link", { name: "查看架构图" })).toHaveCount(0);
  await summary.getByRole("button", { name: "查看设计规格" }).click();
  const designDialog = page.getByTestId("disc-design-spec-dialog");
  await expect(designDialog).toBeVisible();
  await expect(designDialog.getByRole("heading", { name: "设计规格" })).toBeVisible();
  await expect(designDialog.getByText("座位查询界面")).toBeVisible();
  await expect(designDialog.getByText("查询与上报 API")).toBeVisible();
  expect(page.url()).toContain(`/projects/${projectId}`);
  await page.screenshot({ path: test.info().outputPath("discussion-05-design-spec.png"), fullPage: true });
  await designDialog.getByRole("button", { name: "关闭" }).click();
  await expect(designDialog).toHaveCount(0);
  // 工作台规格栏是需求规格 + 设计规格正文。模块图画在「流程图」，不放进规格。
  await page.goto(`${FRONTEND}/workstation/${runId}?view=spec#design-spec`);
  const designSpec = page.getByTestId("spec-design");
  await expect(designSpec).toBeVisible();
  await expect(designSpec.getByRole("heading", { name: "设计规格" })).toBeVisible();
  await expect(designSpec.getByText("座位查询界面")).toBeVisible();
  await expect(designSpec.getByText("查询与上报 API")).toBeVisible();
  await expect(page.getByTestId("architecture-preview")).toHaveCount(0);
  await page.screenshot({ path: test.info().outputPath("discussion-05-workstation-design.png"), animations: "disabled", fullPage: true });
  await page.getByRole("button", { name: "流程图", exact: true }).click();
  const packageNodes = page.locator(".flow-node.package-node");
  await expect(packageNodes).toHaveCount(3);
  await packageNodes.first().click();
  await expect(packageNodes).toHaveCount(0);
  await expect(page.getByRole("button", { name: "← 全部工作包" })).toBeVisible();
  await page.getByRole("button", { name: "← 全部工作包" }).click();
  await expect(packageNodes).toHaveCount(3);
  await expect(page.getByRole("heading", { name: "PLAN基线确认" })).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("discussion-05-plan.png"), fullPage: true });
  const currentRun = await (await request.get(`${API}/runs/${runId}`)).json();
  const planGate = currentRun.gates.find((gate: any) => gate.status === "pending" && gate.kind === "PLAN基线确认");
  expect(planGate).toBeTruthy();
  const approved = await request.post(`${API}/gates/${planGate.id}/resolve`, {
    data: { decision: "approve", expected_revision: currentRun.revision },
  });
  expect(approved.ok(), await approved.text()).toBeTruthy();
  // schedule 会等待就绪闭包全部执行完（编码+验收+评审+合并）才返回，真实子进程需要几分钟。
  const scheduled = await request.post(`${API}/runs/${runId}/schedule`, { data: {}, timeout: 600000 });
  expect(scheduled.ok(), await scheduled.text()).toBeTruthy();
  await expect.poll(async () => (await (await request.get(`${API}/runs/${runId}/tasks`)).json())
    .map((task: any) => task.state), { timeout: 120000 }).toEqual(["done", "done", "done", "done"]);
  const completedTasks = await (await request.get(`${API}/runs/${runId}/tasks`)).json();
  for (const task of completedTasks) {
    expect(task.evidence.some((item: any) => item.kind === "simulated")).toBeTruthy();
  }
  // 验收报告会真实运行验收命令与回归测试，同样需要数分钟。
  const acceptance = await request.post(`${API}/runs/${runId}/accept`, { timeout: 600000 });
  expect(acceptance.ok(), await acceptance.text()).toBeTruthy();
  const { gate: acceptanceGate } = await acceptance.json();
  expect(acceptanceGate.payload.pass).toBe(true);
  const finalRun = await (await request.get(`${API}/runs/${runId}`)).json();
  const finished = await request.post(`${API}/gates/${acceptanceGate.id}/resolve`, {
    data: { decision: "approve", expected_revision: finalRun.revision },
  });
  expect(finished.ok(), await finished.text()).toBeTruthy();
  expect((await (await request.get(`${API}/runs/${runId}`)).json()).status).toBe("done");
  await page.getByRole("button", { name: "任务", exact: true }).click();
  const planPreview = page.getByTestId("task-plan-preview");
  await expect(planPreview).toContainText("4 / 4");
  await expect(planPreview).toContainText("已完成");
  await page.screenshot({ path: test.info().outputPath("discussion-06-completed.png"), fullPage: true });
  expect(pageErrors).toEqual([]);
});
