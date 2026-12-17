import { expect, test } from "@playwright/test";

const STATIC_RUN = "st-09182750-4271-5e8f-8228-7db27ffb26fd";
const SHOTS = "../docs/design/screenshots/liquid-glass-v2.1";

test("specification reading and searchable task plan", async ({ page }) => {
  test.setTimeout(90000);
  test.info().annotations.push({ type: "fixture", description: "frozen static project; no model or provider calls" });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.continue();
    return route.fulfill({ json: path === "/api/runs" || path === "/api/projects" ? [] : { items: [] } });
  });
  for (const width of [1440, 768]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto(`/workstation/${STATIC_RUN}?view=spec`);
    await expect(page.getByTestId("approved-spec-discussion")).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/spec-${width}.png`, fullPage: true });
    await page.getByTestId("workstation-tabs").getByRole("button", { name: "任务", exact: true }).click();
    await expect(page.getByTestId("task-plan-preview").locator(".task-plan-card")).toHaveCount(540);
    await page.screenshot({ path: `${SHOTS}/tasks-${width}.png`, fullPage: true });
    const search = page.getByRole("textbox", { name: "搜索任务计划" });
    await search.fill("SW1-01");
    await expect(page.getByTestId("task-plan-preview").locator(".task-plan-card")).toHaveCount(1);
    await search.fill("no-such-task");
    await expect(page.getByText("没有匹配的任务，请调整关键词或状态。")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  expect(errors).toEqual([]);
});

test("design failure footer and five-member project header never overlap", async ({ page }) => {
  test.setTimeout(90000);
  test.info().annotations.push({ type: "fixture", description: "mock API: approved SPEC with failed design generation; no real model" });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const bots = ["Zefang", "Lijie", "ZiYuan", "ZhaoCailei", "Jiajun"].map((name, index) => ({
    bot_id: `ui-bot-${index}`, display_name: name, role_template: "developer", status: "active", provider_ref: "dashscope", model: "scripted", slot: "coder", secret_ref: "", tool_policy: [], skill_bindings: [], token_budget: null,
  }));
  const workflow = { stage: "design_pending", run_id: "ui-design-run", spec_approved: true, design_approved: false, design_progress: { status: "failed", step: "architect", attempt: 1, message: "模型输出未通过结构校验，请检查设计内容后重新生成。", reviews: [] } };
  const session = {
    session_id: "ui-session", project_id: "ui-project", leader_bot_id: bots[0].bot_id, participant_bot_ids: bots.map((bot) => bot.bot_id), status: "approved", current_round: 1, budget: { max_rounds: 6, max_tokens: null, max_wallclock_seconds: null, score_gap_threshold: null },
    requirement_snapshot_hash: "ui-fixture", requirement_text: "做一个方便整理和检索学习笔记的团队知识库。", previous_session_id: null, resolution_comment: null, paused: false, created_at: "2026-12-02T10:00:00Z", workflow,
    decision_package: { decision_id: "decision-ui", session_id: "ui-session", requirement_snapshot_hash: "ui-fixture", proposal_ids: [], dissent_items: [], hard_gate_summary: {}, body_md: "## 目标\n让团队共享、整理和检索学习笔记。", sha256: "ui-fixture" },
  };
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.continue();
    let json: unknown = { items: [] };
    if (path === "/api/projects") json = [{ id: "ui-project", name: "记账本", profile: "python-pytest" }];
    else if (path === "/api/bots") json = { items: bots };
    else if (path.endsWith("/memberships")) json = { items: bots.map((bot, index) => ({ project_id: "ui-project", bot_id: bot.bot_id, role_in_project: "dev", is_leader: index === 0 })) };
    else if (path === "/api/runs") json = [{ id: "ui-design-run", project_id: "ui-project", status: "stopped", stage: "5" }];
    else if (path === "/api/runs/ui-design-run") json = { id: "ui-design-run", project_id: "ui-project", status: "stopped", gates: [], workflow };
    else if (path.endsWith("/discussion-sessions")) json = { items: [session] };
    else if (path === "/api/discussion-sessions/ui-session") json = session;
    else if (path.endsWith("/design")) json = { run_id: "ui-design-run", attempt: 1, status: "failed", started: false };
    else if (path.endsWith("/events")) return route.fulfill({ contentType: "text/event-stream", body: ": fixture\n\n" });
    return route.fulfill({ json });
  });
  for (const width of [1440, 1024, 768]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/projects/ui-project");
    await expect(page.getByTestId("disc-design-failure")).toBeVisible();
    const failure = await page.getByTestId("disc-design-failure").boundingBox();
    const history = page.getByRole("button", { name: "查看讨论与评分记录" });
    const footer = await history.boundingBox();
    expect(failure).not.toBeNull(); expect(footer).not.toBeNull();
    expect(footer!.y - (failure!.y + failure!.height)).toBeGreaterThanOrEqual(12);
    const avatars = await page.locator(".ws-page-bar .team-member").evaluateAll((elements) => elements.map((element) => {
      const rect = element.getBoundingClientRect(); return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
    }));
    expect(avatars).toHaveLength(5);
    for (let index = 1; index < avatars.length; index++) {
      expect(avatars[index].top >= avatars[index - 1].bottom || avatars[index].left >= avatars[index - 1].right + 4).toBe(true);
    }
    await page.screenshot({ path: `${SHOTS}/design-header-${width}.png`, fullPage: true });
    await history.click();
    await expect(page.getByRole("button", { name: "返回设计规格" })).toBeVisible();
    await page.getByRole("button", { name: "返回设计规格" }).click();
    await expect(page.getByTestId("disc-design-failure")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  expect(errors).toEqual([]);
});
