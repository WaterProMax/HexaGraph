import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RunTask } from "../../api/types";
import { STATIC_PROJECT_ID, STATIC_RUN_ID } from "../../static/staticProject";
import ProjectWorkstationPage, { ProjectWorkstation, mapTasks } from "./ProjectWorkstationPage";

/**
 * /projects/:id is now the project + discussion surface only: the six 开发任务
 * tabs live in /workstation/:runId. These tests lock the shell, the navigation
 * entry point, the no-run guidance, and the static redirect.
 */
vi.mock("./discussion/DiscussionView", () => ({
  DiscussionView: () => <div data-testid="discussion-view" />,
}));

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location">{`${location.pathname}${location.search}`}</div>;
}

const team = {
  members: [
    {
      bot_id: "bot-leader",
      display_name: "Leader",
      is_leader: true,
      role: "Leader",
      avatar: "",
      color: "#000",
    },
  ] as any,
  onInvite: vi.fn(),
  onManage: vi.fn(),
};

function json(data: unknown) {
  return new Response(JSON.stringify(data), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function stubApi(options: { runs?: unknown[]; grants?: unknown; projects?: unknown[] } = {}) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/members")) return json({ items: [] });
      if (url.includes("/bots")) return json({ items: [] });
      if (url.includes("/execution-grants")) return json(options.grants ?? { items: [] });
      if (url === "/api/runs" || url.startsWith("/api/runs?")) {
        return json(options.runs ?? [{ id: "run-1", project_id: "proj-1", status: "active" }]);
      }
      if (url.startsWith("/api/projects")) {
        return json(options.projects ?? [{ id: "proj-1", name: "自习室项目" }]);
      }
      return json([]);
    }),
  );
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ProjectWorkstation shell", () => {
  it("shows the title, team strip and discussion without the six in-page tabs", () => {
    render(
      <MemoryRouter>
        <ProjectWorkstation
          projectId="proj-1"
          projectName="自习室项目"
          loadState="ready"
          team={team}
          discussionPanel={<div data-testid="discussion-stub" />}
          onShowDiscussion={vi.fn()}
          onShowTasks={vi.fn()}
        />
      </MemoryRouter>,
    );
    expect(screen.getByRole("button", { name: "自习室项目 项目操作" })).toBeTruthy();
    expect(screen.getByTestId("discussion-stub")).toBeTruthy();
    expect(screen.getByRole("button", { name: "项目讨论" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "开发任务" })).toBeTruthy();
    for (const testId of [
      "tab-details",
      "tab-assignment",
      "tab-monitor",
      "tab-evaluation",
      "tab-activity",
      "tab-graph",
      "panel-details",
      "panel-assignment",
      "panel-monitor",
    ]) {
      expect(screen.queryByTestId(testId)).toBeNull();
    }
    expect(document.querySelector('[role="tablist"][aria-label="工作台面板"]')).toBeNull();
  });

  it("keeps project actions behind the title menu and avatars outside", () => {
    render(
      <MemoryRouter>
        <ProjectWorkstation projectId="proj-1" projectName="自习室项目" loadState="ready" team={team} />
      </MemoryRouter>,
    );
    expect(screen.queryByRole("menuitem", { name: /邀请更多 Bot/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "自习室项目 项目操作" }));
    expect(screen.getByRole("menuitem", { name: /邀请更多 Bot/ })).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: /管理项目成员/ })).toBeTruthy();
  });

  it("shows the updated no-run guidance instead of pointing at in-page dispatch", () => {
    const onShowDiscussion = vi.fn();
    render(
      <MemoryRouter>
        <ProjectWorkstation
          projectId="proj-1"
          projectName="自习室项目"
          loadState="ready"
          team={team}
          onShowDiscussion={onShowDiscussion}
          onShowTasks={vi.fn()}
        />
      </MemoryRouter>,
    );
    const empty = screen.getByTestId("ws-empty");
    expect(empty.textContent).toContain("先完成项目讨论与规格确认");
    expect(empty.textContent).not.toContain("任务派发");
    fireEvent.click(screen.getByTestId("ws-empty-back"));
    expect(onShowDiscussion).toHaveBeenCalled();
  });

  it("renders loading, error and forbidden states", () => {
    const { unmount } = render(
      <MemoryRouter>
        <ProjectWorkstation projectId="proj-1" loadState="loading" />
      </MemoryRouter>,
    );
    expect(screen.getByTestId("ws-loading")).toBeTruthy();
    unmount();

    const errorView = render(
      <MemoryRouter>
        <ProjectWorkstation projectId="proj-1" loadState="error" errorText="读取失败" />
      </MemoryRouter>,
    );
    expect(screen.getByTestId("ws-error").textContent).toContain("读取失败");
    errorView.unmount();

    render(
      <MemoryRouter>
        <ProjectWorkstation projectId="proj-1" loadState="forbidden" />
      </MemoryRouter>,
    );
    expect(screen.getByTestId("ws-forbidden")).toBeTruthy();
  });

  it("shows the baseline_stale grant banner", () => {
    render(
      <MemoryRouter>
        <ProjectWorkstation
          projectId="proj-1"
          projectName="自习室项目"
          loadState="ready"
          grantStatus={"stale" as any}
          grantErrorCategory="baseline_stale"
        />
      </MemoryRouter>,
    );
    expect(screen.getByTestId("grant-banner").textContent).toMatch(/基线|stale|重新/);
  });
});

describe("mapTasks", () => {
  const raw = [
    {
      code: "T-01",
      state: "running",
      revision: 4,
      assignment: null,
      card: {
        title: "实现登录",
        role: "coder",
        depends_on: ["T-00"],
        write_set: ["src/login.ts"],
        acceptance: [{ cmd: ["pytest"], pass_criteria: "全部通过" }],
      },
      attempt: { context_injected: true, execution_path: "simulated", skill_bundle_hash: "h1" },
    },
  ] as unknown as RunTask[];

  it("maps backend task states without inventing succeeded", () => {
    const mapped = mapTasks(raw);
    expect(mapped[0]).toMatchObject({
      code: "T-01",
      status: "running",
      role: "coder",
      dependsOn: ["T-00"],
      writeSet: ["src/login.ts"],
      contextInjected: true,
      executionPath: "simulated",
      skillBundleHash: "h1",
      revision: 4,
      assignment: null,
    });
    expect(mapTasks([{ code: "T-03", state: "needs_human" } as RunTask])[0].status).toBe("needs_human");
  });
});

describe("ProjectWorkstationPage entry point", () => {
  it("opens /workstation/:runId from 开发任务 and never reveals local tabs", async () => {
    stubApi();
    render(
      <MemoryRouter initialEntries={["/projects/proj-1"]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "开发任务" }));
    const location = await screen.findByTestId("location");
    expect(location.textContent).toBe("/workstation/run-1");
  });

  it("loads the latest run of this project, not another project's run", async () => {
    stubApi({
      runs: [
        { id: "run-0", project_id: "other", status: "active" },
        { id: "run-1", project_id: "proj-1", status: "active" },
      ],
    });
    render(
      <MemoryRouter initialEntries={["/projects/proj-1"]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "开发任务" }));
    expect((await screen.findByTestId("location")).textContent).toBe("/workstation/run-1");
  });

  it("keeps the discussion when the project has no run yet", async () => {
    stubApi({ runs: [] });
    render(
      <MemoryRouter initialEntries={["/projects/proj-1"]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByTestId("discussion-view")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "开发任务" }));
    expect(await screen.findByTestId("ws-empty")).toBeTruthy();
    expect(screen.queryByTestId("location")).toBeNull();
  });

  it("redirects the exact static project id to the static run workbench", async () => {
    render(
      <MemoryRouter initialEntries={[`/projects/${STATIC_PROJECT_ID}`]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    expect((await screen.findByTestId("location")).textContent).toBe(`/workstation/${STATIC_RUN_ID}`);
  });

  it("does not treat the bare real project UUID as a static project", async () => {
    stubApi({ runs: [] });
    const realId = "1958d688-c67e-4ad1-a667-5e6314ab7efd";
    render(
      <MemoryRouter initialEntries={[`/projects/${realId}`]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByTestId("discussion-view")).toBeTruthy();
    expect(screen.queryByTestId("location")).toBeNull();
  });
});