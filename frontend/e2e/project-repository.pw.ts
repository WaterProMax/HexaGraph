import { expect, test } from "@playwright/test";

test.use({ actionTimeout: 15000 });

test("discussion and development repository views fit desktop and mobile", async ({ page }) => {
  test.setTimeout(240000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const posts: string[] = [];
  let slowRead = true;
  let local = {
    status: "stopped", available: true, reason: "", error: "", source: "file",
    config_hash: "a".repeat(64), source_hash: "b".repeat(64), config: null,
    missing_env: [] as string[], services: [] as { name: string; runtime: string; status: string; url: string; port: number }[],
    logs: [] as { time: string; service: string; text: string }[],
    analysis: { source: "model", languages: ["TypeScript", "Python"], summary: "Vite 前端与 FastAPI 服务", blockers: [], model_slot: "coder" },
  };
  let failNextStart = false;
  const repository = {
    project_id: "workspace-project",
    directory: "D:\\HexaGraph\\frontend\\projects\\communityactivity-12345678",
    repo_path: "D:\\HexaGraph\\frontend\\projects\\communityactivity-12345678",
    git_branch: "project/communityactivity-12345678",
    branch_url: "https://github.com/WaterProMax/HexaGraph/tree/project/communityactivity-12345678",
    sync: { status: "synced", sha: "1".repeat(40), verified_at: "2026-12-03T08:31:00Z", error: "" },
    development_environment: {
      status: "verified", languages: ["TypeScript", "Python"], automation_active: false,
      run_id: "workspace-run", verified_at: "2026-12-06T07:55:28Z",
    },
    environment: { status: "ready", python: "D:\\HexaGraph\\frontend\\projects\\communityactivity-12345678\\.venv\\Scripts\\python.exe" },
    branches: [],
    commits: Array.from({ length: 8 }, (_, index) => ({
      sha: String(index + 1).repeat(40), authored_at: `2026-12-03T08:${String(30 - index).padStart(2, "0")}:00Z`,
      subject: index < 6 ? "docs: record community activity project acceptance and verification" : "chore: configure project workspace and environment",
      author: "HexaGraph",
    })),
  };
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.continue();
    if (route.request().method() === "POST") posts.push(path);
    if (path === "/api/projects") return route.fulfill({ json: [{ id: "workspace-project", name: "社区活动报名微信小程序" }] });
    if (path === "/api/runs") return route.fulfill({ json: [] });
    if (path === "/api/runs/workspace-run") return route.fulfill({ json: {
      id: "workspace-run", project_id: "workspace-project", origin: "discussion_plan",
      status: "waiting", stage: "7", gates: [], idea: "社区活动报名微信小程序",
    } });
    if (path.endsWith("/tasks")) return route.fulfill({ json: [] });
    if (path.endsWith("/artifacts")) return route.fulfill({ json: {
      design_input_status: "plan_confirmed", plan: { tasks: [] },
    } });
    if (path.endsWith("/plan-schedule")) return route.fulfill({ json: { span: 0, tasks: [], critical_path: [] } });
    if (path.endsWith("/budget")) return route.fulfill({ json: { used: 0, limit: 1 } });
    if (path.endsWith("/events")) return route.fulfill({ contentType: "text/event-stream", body: ": ping\n\n" });
    if (path.endsWith("/events/history")) return route.fulfill({ json: [] });
    if (path.endsWith("/repository")) return route.fulfill({ json: repository });
    if (path.endsWith("/repository/sync")) return route.fulfill({ json: repository.sync });
    if (path.endsWith("/local-run/prepare")) {
      local = { ...local, status: "prepared", error: "" };
      return route.fulfill({ json: local });
    }
    if (path.endsWith("/local-run/start")) {
      local = { ...local, status: failNextStart ? "failed" : "analyzing", error: failNextStart ? "本机缺少 Go 工具链" : "" };
      return route.fulfill({ json: local });
    }
    if (path.endsWith("/local-run/stop")) {
      local = { ...local, status: "stopped", services: [], error: "" };
      return route.fulfill({ json: local });
    }
    if (path.endsWith("/local-run")) {
      if (slowRead) {
        await new Promise((resolve) => setTimeout(resolve, 3000));
      }
      if (local.status === "analyzing") local = { ...local, status: "running",
        services: [{ name: "web", runtime: "node", status: "running", url: "http://127.0.0.1:4321", port: 4321 }],
        logs: [{ time: "2026-12-03T08:00:00Z", service: "web", text: "健康检查通过；本地服务已经启动" }] };
      return route.fulfill({ json: local });
    }
    return route.fulfill({ json: { items: [] } });
  });
  for (const width of [1440, 1024, 768, 390]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/projects/workspace-project");
    const panel = page.getByLabel("项目文件与 Git");
    await expect(panel).toBeVisible({ timeout: 30000 });
    await panel.locator(":scope > summary").click();
    await expect(panel.getByRole("region", { name: "应用预览" }).getByText("未启动", { exact: true })).toBeVisible({ timeout: 15000 });
    slowRead = false;
    await expect(panel.getByText(repository.directory, { exact: true })).toBeVisible();
    await expect(panel.getByRole("link", { name: /GitHub 分支/ })).toHaveAttribute("href", repository.branch_url);
    await panel.getByRole("button", { name: /同步项目分支/ }).click();
    await expect(panel.getByRole("button", { name: /同步项目分支/ })).toBeEnabled();
    await expect(panel.getByRole("button", { name: "准备预览环境", exact: true })).toHaveCount(0);
    await panel.getByText("高级设置", { exact: true }).click();
    await panel.getByRole("button", { name: "准备预览环境", exact: true }).click();
    await page.getByRole("button", { name: "确认并准备" }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(panel.getByRole("button", { name: "准备预览环境", exact: true })).toBeEnabled();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    const overflow = await panel.evaluate((element) =>
      [...element.querySelectorAll("button, dd, li")].some((item) => item.scrollWidth > item.clientWidth + 2),
    );
    expect(overflow).toBe(false);
    await page.screenshot({ path: `../.tmp-shots/project-repository-${width}.png`, fullPage: true });

    await page.goto("/workstation/workspace-run");
    const tabs = page.getByTestId("workstation-tabs");
    await expect(tabs).toBeVisible({ timeout: 30000 });
    await expect(tabs.getByRole("button")).toHaveText(["流程图", "规格", "任务", "派发", "执行", "文件与 Git"]);
    await tabs.getByRole("button", { name: "文件与 Git", exact: true }).click();
    await expect(page).toHaveURL(/view=repository/);
    const records = page.getByRole("region", { name: "项目文件与 Git" });
    await expect(records.getByText(repository.directory, { exact: true })).toBeVisible();
    await expect(records.getByText(repository.sync.sha, { exact: true })).toBeVisible();
    await expect(records.getByText("最近准备通过")).toBeVisible();
    await expect(records.getByText("最近验证通过")).toBeVisible();
    await expect(records.getByRole("heading", { name: "提交记录" })).toBeVisible();
    await expect(records.getByRole("list", { name: "Git 提交历史" }).getByRole("listitem")).toHaveCount(8);
    await expect(records.getByText("最新", { exact: true })).toHaveCount(1);
    await expect(records.getByRole("link", { name: /GitHub 分支/ })).toHaveAttribute("href", repository.branch_url);
    await expect(records.locator(":scope > summary")).toHaveCount(0);
    await records.getByRole("button", { name: /同步项目分支/ }).click();
    await expect(records.getByRole("button", { name: /同步项目分支/ })).toBeEnabled();
    await records.getByText("高级设置", { exact: true }).click();
    await records.getByRole("button", { name: "准备预览环境", exact: true }).click();
    await page.getByRole("button", { name: "确认并准备" }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(records.getByRole("button", { name: "准备预览环境", exact: true })).toBeEnabled();
    await page.reload();
    await expect(page.getByTestId("repository-tab")).toBeVisible({ timeout: 30000 });
    await expect(records.getByText(repository.directory, { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    expect(await records.evaluate((element) =>
      [...element.querySelectorAll("button, dd, li, header")].some((item) => item.scrollWidth > item.clientWidth + 2),
    )).toBe(false);
    expect(await tabs.evaluate((element) => {
      const buttons = [...element.querySelectorAll("button")].map((button) => button.getBoundingClientRect());
      return buttons.every((rect, index) => rect.left >= 0 && rect.right <= innerWidth &&
        buttons.slice(index + 1).every((other) =>
          rect.right <= other.left || other.right <= rect.left || rect.bottom <= other.top || other.bottom <= rect.top));
    })).toBe(true);
    await page.screenshot({ path: `../.tmp-shots/repository-ui-${width}.png`, fullPage: true });
    const runner = records.getByRole("region", { name: "应用预览" });
    const before = posts.length;
    await runner.getByRole("button", { name: /启动预览|重新启动/ }).click();
    await page.getByRole("button", { name: "取消", exact: true }).click();
    expect(posts).toHaveLength(before);
    await runner.getByRole("button", { name: /启动预览|重新启动/ }).click();
    await page.getByRole("button", { name: "确认并启动" }).click();
    await expect(runner.getByRole("link", { name: /打开应用/ })).toHaveAttribute("href", "http://127.0.0.1:4321", { timeout: 15000 });
    await expect(runner.getByLabel("运行日志内容")).toContainText("健康检查通过");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: `../.tmp-shots/local-run-running-${width}.png`, fullPage: true });
    await runner.getByRole("button", { name: "停止", exact: true }).click();
    await expect(runner.getByRole("link")).toHaveCount(0);
    failNextStart = true;
    await runner.getByRole("button", { name: "重新启动", exact: true }).click();
    await page.getByRole("button", { name: "确认并启动" }).click();
    await expect(runner.getByRole("alert")).toHaveText("本机缺少 Go 工具链");
    await expect(runner.getByRole("link")).toHaveCount(0);
    await page.screenshot({ path: `../.tmp-shots/local-run-failed-${width}.png`, fullPage: true });
    failNextStart = false;
    local = { ...local, status: "stopped", services: [], error: "" };
  }
  repository.sync.status = "failed";
  repository.sync.error = "GitHub 身份验证失败，请检查登录凭据";
  repository.environment.status = "created";
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.reload();
    const records = page.getByRole("region", { name: "项目文件与 Git" });
    await expect(records.getByText("同步失败", { exact: true })).toBeVisible({ timeout: 30000 });
    await expect(records.getByText("尚未准备预览")).toBeVisible();
    await expect(records.getByText("最近验证通过")).toBeVisible();
    await expect(records.getByText("依赖待准备")).toHaveCount(0);
    await expect(records.getByRole("alert")).toHaveText(repository.sync.error);
    await expect(records.getByRole("link", { name: /GitHub 分支/ })).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: `../.tmp-shots/repository-ui-pending-${width}.png`, fullPage: true });
  }
  repository.development_environment.automation_active = true;
  await page.reload();
  const preview = page.getByRole("region", { name: "应用预览" });
  await expect(preview.getByRole("button", { name: /启动预览|重新启动/ })).toBeDisabled();
  await preview.getByText("高级设置", { exact: true }).click();
  await expect(preview.getByRole("button", { name: "准备预览环境", exact: true })).toBeDisabled();
  await expect(preview.getByRole("button", { name: "编辑运行配置", exact: true })).toBeDisabled();
  expect(posts).toContain("/api/projects/workspace-project/repository/sync");
  expect(posts).toContain("/api/projects/workspace-project/local-run/prepare");
  expect(posts).toContain("/api/projects/workspace-project/local-run/start");
  expect(posts).toContain("/api/projects/workspace-project/local-run/stop");
  expect(errors).toEqual([]);
});
