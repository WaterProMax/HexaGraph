import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProjectRepositoryPanel } from "./ProjectRepositoryPanel";

const repository = {
  project_id: "one", directory: "D:\\HexaGraph\\Test3\\frontend\\projects\\ca-12345678",
  repo_path: "D:\\HexaGraph\\Test3\\frontend\\projects\\ca-12345678",
  git_branch: "project/ca-12345678",
  branch_url: "https://github.com/WaterProMax/HexaGraph/tree/project/ca-12345678",
  sync: { status: "synced", sha: "a".repeat(40) }, environment: { status: "created" },
  commits: [{ sha: "a".repeat(40), authored_at: "2026-12-03T08:00:00Z", subject: "initialize project" }],
};
const local = {
  status: "stopped", source_hash: "b".repeat(64), config_hash: "", config: null,
  logs: [], services: [], missing_env: [], analysis: null,
};
function respond(url: string, value: unknown = repository) {
  return new Response(JSON.stringify(url.endsWith("/local-run") ? local : value));
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("ProjectRepositoryPanel", () => {
  it("reviews changes and submits the exact revision only on confirmation", async () => {
    const posts: string[] = [];
    const revision = "3".repeat(64);
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") posts.push(url);
      if (url.endsWith("/review")) return respond(url, {branch:repository.git_branch, revision, files:["app.js"], diff:"+App({})"});
      if (url.endsWith("/sync")) {
        expect(JSON.parse(String(init?.body))).toEqual({revision, confirm_commit:true});
        return respond(url, repository.sync);
      }
      return respond(url, {...repository, changes:{count:1}, environment:{status:"external_preview",kind:"wechat"},
        progress:{done:2,total:2,accepted:true,passed:3,checks:3}});
    }));
    render(<ProjectRepositoryPanel projectId="one" standalone />);
    fireEvent.click(await screen.findByText("审查改动并同步"));
    expect(await screen.findByText("+App({})")).toBeTruthy();
    expect(posts).toEqual(["/api/projects/one/repository/review"]);
    expect(screen.getByText("待微信开发者工具预览")).toBeTruthy();
    expect(screen.getByText(/验收通过.*3\/3/)).toBeTruthy();
    fireEvent.click(screen.getByText("确认提交并同步项目分支"));
    await screen.findByText(/远端提交已核验/);
    expect(posts[1]).toBe("/api/projects/one/repository/sync");
  });
  it("shows directory, remote branch, verified SHA and history", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => respond(url)));
    render(<ProjectRepositoryPanel projectId="one" />);
    expect(screen.getByLabelText("项目文件与 Git").tagName).toBe("DETAILS");
    expect(await screen.findByText(repository.directory)).toBeTruthy();
    expect(screen.getByRole("link", { name: /GitHub 分支/ }).getAttribute("href")).toBe(repository.branch_url);
    expect(screen.getByText(repository.sync.sha)).toBeTruthy();
    expect(screen.getByText("initialize project")).toBeTruthy();
  });

  it("keeps preparation in advanced preview settings and confirms before any writes", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") calls.push(url);
      return respond(url, { ...repository, sync: { status: "failed", error: "Authentication required" } });
    }));
    render(<ProjectRepositoryPanel projectId="one" />);
    expect(await screen.findByText("Authentication required")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /GitHub 分支/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /同步项目分支/ }));
    await waitFor(() => expect(calls).toContain("/api/projects/one/repository/sync"));
    await screen.findByRole("button", { name: "启动预览" });
    expect(screen.queryByRole("button", { name: /准备项目环境|一键启动/ })).toBeNull();
    expect(screen.getByText("高级设置").closest("details")?.open).toBe(false);
    fireEvent.click(screen.getByText("高级设置"));
    fireEvent.click(screen.getByRole("button", { name: "准备预览环境" }));
    expect(await screen.findByRole("dialog", { name: "准备预览环境" })).toBeTruthy();
    expect(calls).not.toContain("/api/projects/one/environment/prepare");
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
  });

  it("renders standalone records immediately and allows retry after an initial read failure", async () => {
    const fetch = vi.fn()
      .mockRejectedValueOnce(new Error("Network unavailable"))
      .mockResolvedValue(new Response(JSON.stringify({ ...repository, commits: [] })));
    vi.stubGlobal("fetch", fetch);
    render(<ProjectRepositoryPanel projectId="one" standalone />);
    expect(screen.getByRole("region", { name: "项目文件与 Git" }).querySelector("summary")).toBeNull();
    expect(await screen.findByText("Network unavailable")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重新读取项目记录" }));
    expect(await screen.findByText(repository.directory)).toBeTruthy();
    expect(screen.queryByText("Network unavailable")).toBeNull();
    expect(screen.getByText("暂无 Git 提交记录。")).toBeTruthy();
  });

  it("groups workspace, Python environment and a latest-marked commit timeline", async () => {
    const python = `${repository.directory}\\.venv\\Scripts\\python.exe`;
    const verifiedAt = "2026-12-03T08:01:00Z";
    vi.stubGlobal("fetch", vi.fn(async (url: string) => respond(url, {
      ...repository,
      environment: { status: "ready", python },
      development_environment: { status: "not_configured", languages: [], automation_active: false },
      sync: { ...repository.sync, verified_at: verifiedAt },
      commits: [
        { ...repository.commits[0], author: "HexaGraph" },
        { ...repository.commits[0], sha: "b".repeat(40), subject: "previous commit" },
      ],
    })));
    render(<ProjectRepositoryPanel projectId="one" standalone />);
    const workspace = await screen.findByRole("region", { name: "项目仓库信息" });
    expect(within(workspace).getByText(repository.directory)).toBeTruthy();
    expect(workspace.querySelector(`time[datetime="${verifiedAt}"]`)).toBeTruthy();
    const environment = screen.getByRole("complementary", { name: "环境状态" });
    expect(within(environment).getByText("最近准备通过")).toBeTruthy();
    expect(within(environment).getByText("暂无验证记录")).toBeTruthy();
    expect(within(environment).getByText(python)).toBeTruthy();
    const commits = within(screen.getByRole("list", { name: "Git 提交历史" })).getAllByRole("listitem");
    expect(commits).toHaveLength(2);
    expect(within(commits[0]).getByText("最新")).toBeTruthy();
    expect(within(commits[1]).queryByText("最新")).toBeNull();
    expect(screen.getByText("2 条")).toBeTruthy();
  });

  it("copies the exact directory without triggering a repository write", async () => {
    const fetch = vi.fn(async (url: string, _init?: RequestInit) => respond(url));
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("fetch", fetch);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    render(<ProjectRepositoryPanel projectId="one" standalone />);
    fireEvent.click(await screen.findByRole("button", { name: "复制项目目录" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(repository.directory));
    expect(await screen.findByText("已复制")).toBeTruthy();
    expect(fetch.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
  });

  it("shows loading before the repository arrives and disables sync while the server is syncing", async () => {
    let resolve!: (value: Response) => void;
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((done) => { resolve = done; })));
    render(<ProjectRepositoryPanel projectId="one" standalone />);
    expect(screen.getByText("正在读取仓库…")).toBeTruthy();
    await act(async () => { resolve(new Response(JSON.stringify({ ...repository, sync: { status: "syncing" } }))); });
    expect(await screen.findByText("同步中")).toBeTruthy();
    expect((screen.getByRole("button", { name: /同步项目分支/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("尚未准备预览")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /GitHub 分支/ })).toBeNull();
  });

  it("keeps verified development independent from an unprepared application preview", async () => {
    const verifiedAt = "2026-12-06T07:55:28Z";
    vi.stubGlobal("fetch", vi.fn(async (url: string) => respond(url, {
      ...repository,
      development_environment: {
        status: "verified", languages: ["JavaScript/TypeScript"], automation_active: false,
        run_id: "current-run", verified_at: verifiedAt,
      },
    })));
    render(<ProjectRepositoryPanel projectId="one" standalone />);
    const environment = await screen.findByRole("complementary", { name: "环境状态" });
    expect(within(environment).getByText("最近验证通过")).toBeTruthy();
    expect(within(environment).getByText("JavaScript/TypeScript")).toBeTruthy();
    expect(within(environment).getByText("尚未准备预览")).toBeTruthy();
    expect(environment.querySelector(`time[datetime="${verifiedAt}"]`)).toBeTruthy();
    expect(screen.queryByText("依赖待准备")).toBeNull();
    expect(await screen.findByRole("button", { name: "启动预览" })).toBeTruthy();
  });

  it("distinguishes an outdated backend from missing verification and refreshes without writes", async () => {
    let updated = false;
    const fetch = vi.fn(async (url: string, _init?: RequestInit) => respond(url, updated ? {
      ...repository,
      development_environment: {
        status: "verified", languages: ["JavaScript/TypeScript"], automation_active: false,
        run_id: "restored-run", verified_at: "2026-12-06T07:58:56Z",
      },
    } : repository));
    vi.stubGlobal("fetch", fetch);
    render(<ProjectRepositoryPanel projectId="one" standalone />);
    expect(await screen.findByText("开发环境状态不可用")).toBeTruthy();
    expect(screen.queryByText("暂无验证记录")).toBeNull();
    updated = true;
    fireEvent.click(screen.getByRole("button", { name: "刷新项目记录" }));
    expect(await screen.findByText("最近验证通过")).toBeTruthy();
    expect(screen.queryByText("开发环境状态不可用")).toBeNull();
    expect(fetch.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
  });

  it("passes automation ownership to the manual preview controls", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => respond(url, {
      ...repository,
      development_environment: { status: "preparing", languages: ["TypeScript"], automation_active: true },
    })));
    render(<ProjectRepositoryPanel projectId="one" standalone />);
    expect(await screen.findByText("正在配置")).toBeTruthy();
    const start = await screen.findByRole("button", { name: "启动预览" });
    expect((start as HTMLButtonElement).disabled).toBe(true);
    expect(start.title).toBe("自动执行进行中");
  });
});
