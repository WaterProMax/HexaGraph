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

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("ProjectRepositoryPanel", () => {
  it("shows directory, remote branch, verified SHA and history", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(repository))));
    render(<ProjectRepositoryPanel projectId="one" />);
    expect(screen.getByLabelText("项目文件与 Git").tagName).toBe("DETAILS");
    expect(await screen.findByText(repository.directory)).toBeTruthy();
    expect(screen.getByRole("link", { name: /GitHub 分支/ }).getAttribute("href")).toBe(repository.branch_url);
    expect(screen.getByText(repository.sync.sha)).toBeTruthy();
    expect(screen.getByText("initialize project")).toBeTruthy();
  });

  it("retries failed synchronization and confirms environment preparation before any writes", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") calls.push(url);
      return new Response(JSON.stringify({ ...repository, sync: { status: "failed", error: "Authentication required" } }));
    }));
    render(<ProjectRepositoryPanel projectId="one" />);
    expect(await screen.findByText("Authentication required")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /GitHub 分支/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /同步项目分支/ }));
    await waitFor(() => expect(calls).toContain("/api/projects/one/repository/sync"));
    await waitFor(() => expect((screen.getByRole("button", { name: /准备项目环境/ }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /准备项目环境/ }));
    expect(await screen.findByRole("dialog", { name: "准备项目环境" })).toBeTruthy();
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
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      ...repository,
      environment: { status: "ready", python },
      sync: { ...repository.sync, verified_at: verifiedAt },
      commits: [
        { ...repository.commits[0], author: "HexaGraph" },
        { ...repository.commits[0], sha: "b".repeat(40), subject: "previous commit" },
      ],
    }))));
    render(<ProjectRepositoryPanel projectId="one" standalone />);
    const workspace = await screen.findByRole("region", { name: "项目仓库信息" });
    expect(within(workspace).getByText(repository.directory)).toBeTruthy();
    expect(workspace.querySelector(`time[datetime="${verifiedAt}"]`)).toBeTruthy();
    const environment = screen.getByRole("complementary", { name: "项目环境" });
    expect(within(environment).getByText("依赖已就绪")).toBeTruthy();
    expect(within(environment).getByText(python)).toBeTruthy();
    expect(environment.getAttribute("data-ready")).toBe("true");
    const commits = within(screen.getByRole("list", { name: "Git 提交历史" })).getAllByRole("listitem");
    expect(commits).toHaveLength(2);
    expect(within(commits[0]).getByText("最新")).toBeTruthy();
    expect(within(commits[1]).queryByText("最新")).toBeNull();
    expect(screen.getByText("2 条")).toBeTruthy();
  });

  it("copies the exact directory without triggering a repository write", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(repository)));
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
    expect(screen.getByText("依赖待准备")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /GitHub 分支/ })).toBeNull();
  });
});
