import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { message } from "antd";
import Workstation from "./Workstation";
import { TaskAssignmentBoard } from "./project/TaskAssignmentBoard";
import { buildWorkstationItems } from "../workstationGraph";

const api = vi.hoisted(() => ({
  projectStorage: vi.fn().mockResolvedValue({ default_root: "D:\\Projects", roots: [], directories: [] }),
  runs: vi.fn(),
  projects: vi.fn(),
  run: vi.fn(),
  artifacts: vi.fn(),
  planSchedule: vi.fn(),
  tasks: vi.fn(),
  budget: vi.fn(),
  pauseRun: vi.fn(),
  resumeRun: vi.fn(),
  resolveGate: vi.fn(),
  schedule: vi.fn(),
  createProject: vi.fn(),
  createDesignRun: vi.fn(),
  terminate: vi.fn(),
  health: vi.fn(),
  memberships: vi.fn(),
  bots: vi.fn(),
  assignTask: vi.fn(),
  control: vi.fn(),
  accept: vi.fn(),
  monitor: vi.fn(),
  trace: vi.fn(),
  discussionSessions: vi.fn(),
  discussionReviews: vi.fn(),
  executionGrants: vi.fn(),
  defects: vi.fn(),
  rework: vi.fn(),
  reworks: vi.fn(),
  reworkPreview: vi.fn(),
  decideRework: vi.fn(),
  executeRework: vi.fn(),
  taskRoleMemory: vi.fn(),
  saveTaskRoleMemory: vi.fn(),
  deleteTaskRoleMemory: vi.fn(),
  memories: vi.fn(),
  createMemory: vi.fn(),
  publishMemory: vi.fn(),
  projectRepository: vi.fn(),
  syncProjectRepository: vi.fn(),
  prepareProjectEnvironment: vi.fn(),
  projectLocalRun: vi.fn(),
  startProjectLocal: vi.fn(),
  stopProjectLocal: vi.fn(),
  saveProjectRunConfig: vi.fn(),
}));

vi.mock("../api/client", () => ({
  api,
  controlEnabled: () => true,
  ApiError: class ApiError extends Error {
    status = 0;
  },
}));

vi.mock("../hooks/useRunEvents", () => ({
  useRunEvents: () => ({
    events: [],
    connection: "live",
    connectionError: "",
    reconnect: vi.fn(),
  }),
}));

vi.mock("../static/staticProject", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../static/staticProject")>();
  return {
    ...actual,
    loadStaticSnapshot: vi.fn().mockResolvedValue({ bots: { items: [] } }),
  };
});

vi.mock("@xyflow/react", () => ({
  ReactFlow: ({
    children,
    nodes = [],
    edges = [],
    nodesDraggable,
    nodesConnectable,
    onNodeClick,
  }: {
    children?: ReactNode;
    nodes?: Array<{
      id: string;
      data?: { status?: string; assignee?: string | null; kind?: string; code?: string };
    }>;
    edges?: Array<{ id: string; source: string; target: string; type?: string }>;
    nodesDraggable?: boolean;
    nodesConnectable?: boolean;
    onNodeClick?: (event: unknown, node: { id: string }) => void;
  }) => (
    <div data-testid="flow" data-draggable={String(nodesDraggable)} data-connectable={String(nodesConnectable)}>
      {nodes.map((node) => (
        <div
          key={node.id}
          data-testid="flow-node"
          data-node-id={node.id}
          data-status={node.data?.status}
          onClick={() => onNodeClick?.({}, { id: node.id })}
        >
          {node.data?.assignee !== undefined && node.data?.kind !== "package" && (
            <span data-testid={`graph-assignee-${node.data.code}`}>
              {node.data.assignee ? `派发：${node.data.assignee}` : "未派发"}
            </span>
          )}
        </div>
      ))}
      {edges.map((edge) => (
        <div key={edge.id} data-testid="flow-edge" data-source={edge.source} data-target={edge.target} data-type={edge.type} />
      ))}
      {children}
    </div>
  ),
  Background: () => null,
  BackgroundVariant: { Dots: "dots" },
  Controls: () => null,
  Handle: () => null,
  MarkerType: { ArrowClosed: "arrow" },
  Position: { Left: "left", Right: "right" },
  useReactFlow: () => ({ fitView: vi.fn(), setViewport: vi.fn() }),
}));

const DEFAULT_IDEA = "做一个帮同学在期末周找到有空位自习室的小程序。";

const projectRepository = {
  project_id: "proj-1",
  repo_path: "D:\\HexaGraph\\frontend\\projects\\zxs-12345678",
  directory: "D:\\HexaGraph\\frontend\\projects\\zxs-12345678",
  git_branch: "project/zxs-12345678",
  branch_url: "https://github.com/WaterProMax/HexaGraph/tree/project/zxs-12345678",
  sync: { status: "synced", sha: "a".repeat(40) },
  environment: { status: "ready" },
  commits: [{ sha: "a".repeat(40), authored_at: "2026-12-03T08:00:00Z", subject: "initialize study room project" }],
};

function designRun(overrides: Record<string, unknown> = {}) {
  return {
    id: "run-1",
    project_id: "proj-1",
    origin: "design_spec",
    status: "waiting",
    stage: "5",
    paused: false,
    idea: "自习室规格",
    gates: [{ id: "gate-1", kind: "DESIGN基线确认", status: "pending", payload: {} }],
    ...overrides,
  };
}

function designArtifacts(overrides: Record<string, unknown> = {}) {
  return {
    design_input_status: "awaiting_confirmation",
    design_input: {
      title: "自习室规格",
      text: "目标：学生查看空闲座位。",
      source: { kind: "file", name: "study.md" },
    },
    ...overrides,
  };
}

const clients = new Set<QueryClient>();

function renderWorkstation(path = "/workstation/run-1") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  clients.add(client);
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/workstation/:id?" element={<Workstation />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function tabButton(label: string) {
  const chips = screen.getByTestId("workstation-tabs");
  return within(chips).getByRole("button", { name: label });
}

function chipLabels() {
  const chips = screen.getByTestId("workstation-tabs");
  return within(chips).getAllByRole("button").map((el) => el.textContent || "");
}

function hiddenOrDisabled(name: string) {
  const el = screen.queryByRole("button", { name, hidden: true });
  return el == null || (el as HTMLButtonElement).disabled;
}

function runPauseResume() {
  return screen.queryByTestId("run-pause-resume");
}

beforeEach(() => {
  api.projectStorage.mockReset().mockResolvedValue({
    default_root: "D:\\Projects", path: "D:\\", roots: ["D:\\"], directories: [],
  });
  class ResizeObserverMock {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  vi.stubGlobal("ResizeObserver", ResizeObserverMock);
  api.runs.mockReset().mockResolvedValue([]);
  api.projects.mockReset().mockResolvedValue([{ id: "proj-1", name: "自习室项目" }]);
  api.run.mockReset().mockResolvedValue(designRun());
  api.artifacts.mockReset().mockResolvedValue(designArtifacts());
  api.planSchedule.mockReset().mockResolvedValue({ span: 0, unit: "points", critical_path: [], tasks: [] });
  api.tasks.mockReset().mockResolvedValue([]);
  api.budget.mockReset().mockResolvedValue({ used: 0, limit: 1 });
  api.pauseRun.mockReset().mockResolvedValue({ paused: true });
  api.resumeRun.mockReset().mockResolvedValue({ paused: false });
  api.resolveGate.mockReset().mockResolvedValue({ ok: true });
  api.schedule.mockReset().mockResolvedValue({ started: [] });
  api.createProject.mockReset().mockResolvedValue({ id: "proj-new" });
  api.createDesignRun.mockReset().mockResolvedValue({ run_id: "run-2", status: "importing", project_id: "proj-1" });
  api.health.mockReset().mockResolvedValue({ status: "ok", schedule_mode: "manual" });
  api.memberships.mockReset().mockResolvedValue({ items: [] });
  api.bots.mockReset().mockResolvedValue({ items: [] });
  api.assignTask.mockReset();
  api.control.mockReset().mockResolvedValue({ ok: true });
  api.accept.mockReset().mockResolvedValue({ ok: true });
  api.monitor.mockReset().mockResolvedValue({ agents: [], groups: [], tasks: [] });
  api.trace.mockReset().mockResolvedValue({ links: [] });
  api.discussionSessions.mockReset().mockResolvedValue({ items: [] });
  api.discussionReviews.mockReset().mockResolvedValue({ items: [] });
  api.executionGrants.mockReset().mockResolvedValue({ items: [] });
  api.defects.mockReset().mockResolvedValue({ items: [] });
  api.rework.mockReset().mockResolvedValue({
    problem: { problem_id: "P-1", run_id: "run-1", workflow_state: "reported", source_refs: [] },
    diagnoses: [],
    decisions: [],
    executions: [],
    verifications: [],
    blockers: [],
  });
  api.reworks.mockReset().mockResolvedValue({ items: [], counts: {} });
  api.reworkPreview.mockReset().mockResolvedValue({ plan: {} });
  api.decideRework.mockReset().mockResolvedValue({});
  api.executeRework.mockReset().mockResolvedValue({});
  sessionStorage.clear();
  api.taskRoleMemory.mockReset().mockResolvedValue(null);
  api.saveTaskRoleMemory.mockReset().mockResolvedValue({});
  api.deleteTaskRoleMemory.mockReset().mockResolvedValue({});
  api.memories.mockReset().mockResolvedValue({ items: [] });
  api.createMemory.mockReset().mockResolvedValue({});
  api.publishMemory.mockReset().mockResolvedValue({});
  api.projectRepository.mockReset().mockResolvedValue(projectRepository);
  api.syncProjectRepository.mockReset().mockResolvedValue({ status: "synced" });
  api.prepareProjectEnvironment.mockReset().mockResolvedValue({ status: "ready" });
});

afterEach(() => {
  cleanup();
  for (const client of clients) client.clear();
  clients.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Workstation design-spec entry", () => {
  it("opens a design_spec run on 从设计规格开始 without the idea-composer default", async () => {
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("design-spec-input")).toBeTruthy());
    expect(screen.getByRole("heading", { name: "设计规格输入" })).toBeTruthy();
    expect(screen.queryByLabelText("产品想法")).toBeNull();
    expect(screen.queryByDisplayValue(DEFAULT_IDEA)).toBeNull();
    expect((screen.getByLabelText("设计规格原文") as HTMLTextAreaElement).value).toBe("目标：学生查看空闲座位。");
    expect((screen.getByLabelText("设计规格标题") as HTMLInputElement).value).toBe("自习室规格");
  });

  it("does not flash the idea composer while a design_spec run is still loading", async () => {
    let resolveRun: ((value: unknown) => void) | undefined;
    api.run.mockReturnValue(
      new Promise((resolve) => {
        resolveRun = resolve;
      }),
    );
    renderWorkstation();
    expect(screen.queryByLabelText("产品想法")).toBeNull();
    expect(screen.queryByDisplayValue(DEFAULT_IDEA)).toBeNull();
    await act(async () => {
      resolveRun?.(designRun());
    });
    await waitFor(() => expect(screen.getByTestId("design-spec-input")).toBeTruthy());
    expect(screen.queryByDisplayValue(DEFAULT_IDEA)).toBeNull();
  });

  it("hides the idea composer and provenance for an existing discussion run", async () => {
    api.run.mockResolvedValue(
      designRun({ origin: "discussion_plan", idea: "我想做一个类似小红书的平台", gates: [] }),
    );
    api.artifacts.mockResolvedValue({
      provenance: { generation_label: "真实模型生成", execution_label: "真实工具执行" },
    });
    api.tasks.mockResolvedValue([]);
    renderWorkstation();
    await waitFor(() =>
      expect(screen.getByTestId("run-summary").textContent).toContain("自习室项目"),
    );
    expect(screen.getByTestId("run-idea").textContent).toContain("我想做一个类似小红书的平台");
    expect(screen.queryByLabelText("产品想法")).toBeNull();
    expect(screen.queryByText("想法输入")).toBeNull();
    expect(screen.queryByTestId("run-provenance")).toBeNull();
    expect(document.querySelector(".topbar")).toBeNull();
    expect(screen.getByTestId("run-actions")).toBeTruthy();
  });

  it("reuses the current project when resubmitting a failed design-spec run", async () => {
    api.artifacts.mockResolvedValue(
      designArtifacts({ design_input_status: "failed", design_input_error_category: "timeout" }),
    );
    api.run.mockResolvedValue(designRun({ status: "stopped", gates: [] }));
    renderWorkstation();
    await waitFor(
      () => expect(screen.getByRole("button", { name: "修改原文后重新提交" })).toBeTruthy(),
      { timeout: 5000 },
    );
    fireEvent.click(screen.getByRole("button", { name: "修改原文后重新提交" }));
    await waitFor(() => expect(api.createDesignRun).toHaveBeenCalled());
    expect(api.createProject).not.toHaveBeenCalled();
    expect(api.createDesignRun.mock.calls[0][0]).toBe("proj-1");
  });

  it("keeps 整理并检查 disabled after navigate while the new run is still importing", async () => {
    let resolveArtifacts: ((value: unknown) => void) | undefined;
    api.artifacts.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveArtifacts = resolve;
        }),
    );
    api.run.mockImplementation(async (id?: string) => {
      if (id === "run-2") return designRun({ id: "run-2", idea: "新导入规格", gates: [] });
      return designRun();
    });

    renderWorkstation("/workstation");
    fireEvent.click(screen.getByText("从设计规格开始"));
    await waitFor(() => expect(screen.getByTestId("design-spec-input")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("设计规格原文"), {
      target: { value: "目标：学生查看空闲座位。" },
    });
    fireEvent.click(screen.getByRole("button", { name: "整理并检查" }));

    await waitFor(() => expect(api.createDesignRun).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByText("新导入规格")).toBeTruthy());
    expect(resolveArtifacts).toBeDefined();
    expect((screen.getByRole("button", { name: /整理并检查/ }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("Workstation buttons follow backend status", () => {
  it("does not report advancement when CR approval returns a failed rewrite", async () => {
    const errorSpy = vi.spyOn(message, "error");
    const successSpy = vi.spyOn(message, "success");
    api.run.mockResolvedValue(designRun({
      origin: "discussion_plan",
      gates: [{ id: "cr-gate", kind: "变更决定", status: "pending", payload: {} }],
    }));
    api.artifacts.mockResolvedValue({});
    api.resolveGate.mockResolvedValue({ status: "rewrite_failed", errors: ["至少要有一个 P0 功能"] });
    renderWorkstation();
    fireEvent.click(await screen.findByRole("button", { name: "批准并推进" }, { timeout: 5000 }));
    await waitFor(() => expect(errorSpy).toHaveBeenCalledWith("变更已批准，但文档重写失败：至少要有一个 P0 功能"));
    expect(successSpy).not.toHaveBeenCalled();
  });

  it("reports pending baseline confirmation instead of completed advancement for a CR candidate", async () => {
    const successSpy = vi.spyOn(message, "success");
    api.run.mockResolvedValue(designRun({
      origin: "discussion_plan",
      gates: [{ id: "cr-gate", kind: "变更决定", status: "pending", payload: {} }],
    }));
    api.artifacts.mockResolvedValue({});
    api.resolveGate.mockResolvedValue({ status: "awaiting_baseline_reapproval" });
    renderWorkstation();
    fireEvent.click(await screen.findByRole("button", { name: "批准并推进" }, { timeout: 5000 }));
    await waitFor(() => expect(successSpy).toHaveBeenCalledWith("变更已批准，更新后的文档等待基线确认"));
  });

  it("does not let automatic gate advancement approve local execution", async () => {
    api.run.mockResolvedValue(designRun({
      origin: "discussion_plan", stage: "6", plan_hash: "a".repeat(64),
      gates: [{ id: "plan-gate", kind: "PLAN基线确认", status: "pending", payload: {} }],
    }));
    api.artifacts.mockResolvedValue(designArtifacts({ design_input_status: "plan_confirmed" }));
    renderWorkstation();
    expect(await screen.findByRole("button", { name: "批准并自动执行" }, { timeout: 5000 })).toBeTruthy();
    fireEvent.click(screen.getByRole("switch", { name: "自动过关" }));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 800)); });
    expect(api.resolveGate).not.toHaveBeenCalled();
  });

  it("disables the old automatic gate switch when the automation driver owns the run", async () => {
    api.run.mockResolvedValue(designRun({
      stage: "7", gates: [], automation: { status: "executing" },
    }));
    renderWorkstation();
    expect(await screen.findByText("Bot 正在执行任务")).toBeTruthy();
    expect((screen.getByRole("switch", { name: "自动过关" }) as HTMLButtonElement).disabled).toBe(true);
    expect(api.resolveGate).not.toHaveBeenCalled();
  });

  it("shows the latest plan error and never auto-retries it", async () => {
    api.run.mockResolvedValue(designRun({
      origin: "discussion_plan",
      stage: "6",
      gates: [
        { id: "old", kind: "文档检查失败", status: "pending", payload: { retry: "plan", errors: ["旧错误"] } },
        { id: "latest", kind: "文档检查失败", status: "pending", payload: { retry: "plan", errors: ["验收字段缺失"] } },
      ],
    }));
    renderWorkstation();
    expect(await screen.findByText("验收字段缺失")).toBeTruthy();
    expect(screen.queryByText("旧错误")).toBeNull();
    expect(screen.getByTestId("stage-overview").textContent).toContain("失败/需处理");
    fireEvent.click(screen.getByRole("switch", { name: "自动过关" }));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 800)); });
    expect(api.resolveGate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "确认重试" }));
    await waitFor(() => expect(api.resolveGate).toHaveBeenCalledWith("latest", "approve", {}));
  });

  it.each(["stopped", "terminated", "done"])("does not offer pause or resume when the run is %s", async (status) => {
    api.run.mockResolvedValue(designRun({ status, gates: [], paused: false }));
    renderWorkstation();
    await waitFor(() =>
      expect(screen.getByTestId("run-status-line").textContent).toMatch(
        status === "done" ? /已完成/ : status === "stopped" ? /已停止/ : /已终止/,
      ),
    );
    expect(runPauseResume()).toBeNull();
    expect(hiddenOrDisabled("暂停")).toBe(true);
    expect(hiddenOrDisabled("恢复")).toBe(true);
  });

  it("shows resume and keeps schedule disabled while paused", async () => {
    api.run.mockResolvedValue(designRun({ paused: true, stage: "7", gates: [] }));
    api.tasks.mockResolvedValue([{ code: "T-01", state: "ready", revision: 1 }]);
    renderWorkstation();
    await waitFor(() => expect(runPauseResume()).toBeTruthy());
    expect(runPauseResume()?.getAttribute("aria-label")).toBe("恢复");
    expect((runPauseResume() as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByTestId("run-pause-resume")?.textContent).toContain("恢复");
    const schedule = screen.getByRole("button", { name: "调度执行" });
    expect((schedule as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "立即调度" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("locks approve and reject together while a gate request is pending", async () => {
    let finish: ((value: unknown) => void) | undefined;
    api.resolveGate.mockReturnValue(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    renderWorkstation();
    await waitFor(() => expect(screen.getByRole("button", { name: "批准并推进" })).toBeTruthy(), { timeout: 5000 });
    fireEvent.click(screen.getByRole("button", { name: "批准并推进" }));
    await waitFor(() => {
      expect((screen.getByRole("button", { name: "批准并推进" }) as HTMLButtonElement).disabled).toBe(true);
      expect((screen.getByRole("button", { name: /驳回/ }) as HTMLButtonElement).disabled).toBe(true);
    });
    await act(async () => {
      finish?.({ ok: true });
    });
  });

  it("does not auto-approve while gates are locked for import", async () => {
    api.artifacts.mockResolvedValue(designArtifacts({ design_input_status: "importing" }));
    renderWorkstation();
    await waitFor(() => expect(screen.getByRole("switch", { name: "自动过关" })).toBeTruthy());
    fireEvent.click(screen.getByRole("switch", { name: "自动过关" }));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 800));
    });
    expect(api.resolveGate).not.toHaveBeenCalled();
  });

  it("does not allow approve or schedule while importing", async () => {
    api.run.mockResolvedValue(designRun({ stage: "7" }));
    api.artifacts.mockResolvedValue(designArtifacts({ design_input_status: "importing" }));
    api.tasks.mockResolvedValue([{ code: "T-01", state: "ready", revision: 1 }]);
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("design-spec-input")).toBeTruthy());
    expect((screen.getByRole("button", { name: "批准并推进" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: /驳回/ }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: /调度执行/ }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "整理并检查" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("warns when the run status query fails and does not offer pause or approve", async () => {
    api.run.mockRejectedValue(new Error("状态不可用"));
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("run-status-error")).toBeTruthy());
    expect(screen.getByTestId("run-status-error").textContent).toMatch(/状态查询失败/);
    expect(runPauseResume()).toBeNull();
    expect(hiddenOrDisabled("暂停")).toBe(true);
    expect(hiddenOrDisabled("恢复")).toBe(true);
    expect(screen.queryByRole("button", { name: "批准并推进" })).toBeNull();
  });

  it("shows failure feedback for pause and does not pretend the run paused", async () => {
    const errorSpy = vi.spyOn(message, "error");
    const successSpy = vi.spyOn(message, "success");
    api.pauseRun.mockRejectedValue(new Error("暂停被拒绝"));
    renderWorkstation();
    await waitFor(() => expect(runPauseResume()).toBeTruthy());
    fireEvent.click(runPauseResume()!);
    await waitFor(() => expect(errorSpy).toHaveBeenCalled());
    expect(String(errorSpy.mock.calls[0][0])).toMatch(/暂停失败|暂停被拒绝/);
    expect(successSpy).not.toHaveBeenCalled();
    expect(screen.queryByText("已暂停")).toBeNull();
  });

  it("shows success feedback for pause, resume, approve, and reject", async () => {
    const successSpy = vi.spyOn(message, "success");
    renderWorkstation();
    await waitFor(() => expect(runPauseResume()).toBeTruthy());
    fireEvent.click(runPauseResume()!);
    await waitFor(() => expect(successSpy.mock.calls.some((call) => String(call[0]).includes("已暂停"))).toBe(true));

    api.run.mockResolvedValue(designRun({ paused: true }));
    fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    await waitFor(() => expect(runPauseResume()?.getAttribute("aria-label")).toBe("恢复"));
    fireEvent.click(runPauseResume()!);
    await waitFor(() => expect(successSpy.mock.calls.some((call) => String(call[0]).includes("已恢复"))).toBe(true));

    fireEvent.click(screen.getByRole("button", { name: "批准并推进" }));
    await waitFor(() => expect(successSpy.mock.calls.some((call) => String(call[0]).includes("已批准"))).toBe(true));

    successSpy.mockClear();
    fireEvent.click(screen.getByRole("button", { name: /驳回/ }));
    await waitFor(() => expect(successSpy.mock.calls.some((call) => String(call[0]).includes("已驳回"))).toBe(true));
  });

  it("shows click-to-schedule copy in manual mode even when provenance is preset", async () => {
    api.run.mockResolvedValue(
      designRun({
        stage: "7",
        gates: [],
        provenance: {
          generation: "preset",
          generation_label: "预置测试输出（scripted）",
          execution: "simulated",
          execution_label: "模拟执行（预置工具调用）",
        },
      }),
    );
    api.artifacts.mockResolvedValue(
      designArtifacts({
        provenance: {
          generation: "preset",
          generation_label: "预置测试输出（scripted）",
          execution: "simulated",
          execution_label: "模拟执行（预置工具调用）",
        },
      }),
    );
    api.tasks.mockResolvedValue([{ code: "T-01", state: "ready", revision: 1 }]);
    api.health.mockResolvedValue({ status: "ok", schedule_mode: "manual" });
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("schedule-notice")).toBeTruthy());
    expect(screen.getByTestId("schedule-notice").textContent).toContain("请点击调度执行");
    expect(screen.getByTestId("schedule-notice").textContent).not.toContain("每 5 秒自动调度");
    expect(screen.queryByTestId("run-provenance")).toBeNull();
  });

  it("keeps preset labels after remount and still follows auto schedule_mode", async () => {
    const provenance = {
      generation: "preset",
      generation_label: "预置测试输出（scripted）",
      execution: "simulated",
      execution_label: "模拟执行（预置工具调用）",
    };
    api.health.mockResolvedValue({ status: "ok", schedule_mode: "auto" });
    api.run.mockResolvedValue(designRun({ stage: "7", gates: [], provenance }));
    api.artifacts.mockResolvedValue(designArtifacts({ provenance }));
    api.tasks.mockResolvedValue([{ code: "T-01", state: "ready", revision: 1 }]);
    const { unmount } = renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("schedule-notice").textContent).toContain("每 5 秒自动调度"));
    expect(screen.queryByTestId("run-provenance")).toBeNull();
    unmount();
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("schedule-notice")).toBeTruthy());
    expect(screen.queryByTestId("run-provenance")).toBeNull();
    expect(screen.getByTestId("schedule-notice").textContent).toContain("每 5 秒自动调度");
    expect(screen.queryByText("请点击调度执行")).toBeNull();
  });

  it("shows failure feedback for resume and does not pretend the run resumed", async () => {
    const errorSpy = vi.spyOn(message, "error");
    const successSpy = vi.spyOn(message, "success");
    api.run.mockResolvedValue(designRun({ paused: true }));
    api.resumeRun.mockRejectedValue(new Error("恢复被拒绝"));
    renderWorkstation();
    await waitFor(() => expect(runPauseResume()?.getAttribute("aria-label")).toBe("恢复"));
    fireEvent.click(runPauseResume()!);
    await waitFor(() => expect(errorSpy).toHaveBeenCalled());
    expect(String(errorSpy.mock.calls[0][0])).toMatch(/恢复失败|恢复被拒绝/);
    expect(successSpy).not.toHaveBeenCalled();
    expect(runPauseResume()?.getAttribute("aria-label")).toBe("恢复");
    await waitFor(() => expect(screen.getByTestId("run-status-line").textContent).toContain("运行已暂停"));
  });

  it("rejects DESIGN with success feedback and keeps the original text for resubmit", async () => {
    const successSpy = vi.spyOn(message, "success");
    renderWorkstation();
    await waitFor(() => expect(screen.getByRole("button", { name: "驳回（需改原文重提）" })).toBeTruthy(), { timeout: 5000 });
    fireEvent.click(screen.getByRole("button", { name: "驳回（需改原文重提）" }));
    await waitFor(() => expect(api.resolveGate).toHaveBeenCalledWith("gate-1", "reject", {}));
    expect(successSpy.mock.calls.some((call) => String(call[0]).includes("已驳回"))).toBe(true);
    expect((screen.getByLabelText("设计规格原文") as HTMLTextAreaElement).value).toBe("目标：学生查看空闲座位。");
  });

  it("adds repository records after the five workflow views and absorbs the old six tabs", async () => {
    api.artifacts.mockResolvedValue(
      designArtifacts({
        spec: { features: [{ code: "F1", title: "查看空闲座位" }] },
        design: { modules: [{ code: "M1", name: "座位查询" }] },
        plan: { tasks: [{ code: "T-01", title: "实现座位查询", depends_on: [] }] },
      }),
    );
    api.tasks.mockResolvedValue([{ code: "T-01", state: "ready", revision: 1, card: { depends_on: [] } }]);
    renderWorkstation();
    await waitFor(() => expect(tabButton("流程图")).toBeTruthy());
    for (const label of ["流程图", "规格", "任务", "派发", "执行", "文件与 Git"]) {
      expect(tabButton(label)).toBeTruthy();
    }
    expect(chipLabels()).toEqual(["流程图", "规格", "任务", "派发", "执行", "文件与 Git"]);

    // 规格 = 需求规格 + 设计规格正文，不放架构图画布。
    fireEvent.click(tabButton("规格"));
    await waitFor(() => expect(screen.getByTestId("spec-approved")).toBeTruthy());
    const designSpec = screen.getByTestId("spec-design");
    expect(within(designSpec).getByRole("heading", { name: "设计规格" })).toBeTruthy();
    expect(within(designSpec).getByText("座位查询")).toBeTruthy();
    expect(screen.queryByTestId("architecture-preview")).toBeNull();
    expect(within(screen.getByTestId("spec-tab")).queryByText("开发任务分解")).toBeNull();

    // 任务 = plan + persisted constraints for the selected task.
    fireEvent.click(tabButton("任务"));
    await waitFor(() => expect(screen.getByTestId("task-tab")).toBeTruthy());
    expect(screen.getByTestId("task-plan-preview")).toBeTruthy();
    expect(screen.queryByTestId("task-gantt")).toBeNull();
    expect(screen.getByTestId("task-constraints")).toBeTruthy();
    expect(screen.getByText("输入与约束")).toBeTruthy();

    // 派发 = the shared assignment board, not a second dispatch system.
    fireEvent.click(tabButton("派发"));
    await waitFor(() => expect(screen.getByText("任务派发")).toBeTruthy());

    // 执行 = CPM gantt + monitor + timeline + trace + evaluation; timeline stays events.
    fireEvent.click(tabButton("执行"));
    await waitFor(() => expect(screen.getByTestId("exec-tab")).toBeTruthy());
    expect(screen.getByTestId("task-gantt")).toBeTruthy();
    expect(screen.getByTestId("exec-timeline")).toBeTruthy();
    expect(screen.getByTestId("requirement-trace-panel")).toBeTruthy();
  }, 30000);

  it("maps every legacy ?view alias onto a canonical view without 404", async () => {
    const cases: Array<[string, string]> = [
      ["plan", "任务"],
      ["details", "任务"],
      ["specs", "规格"],
      ["architecture", "规格"],
      ["activity", "执行"],
      ["monitor", "执行"],
      ["evaluation", "执行"],
      ["graph", "流程图"],
      ["repository", "文件与 Git"],
      ["not-a-tab", "流程图"],
    ];
    for (const [view, label] of cases) {
      const view$ = renderWorkstation(`/workstation/run-1?view=${view}`);
      await waitFor(() => expect(tabButton(label).getAttribute("aria-pressed")).toBe("true"));
      view$.unmount();
    }
  }, 60000);

  it("uses compact single-line progress rows without duplicated raw-state metadata", async () => {
    renderWorkstation();
    await waitFor(() => expect(document.querySelector(".ws-left .phase-items .row")).toBeTruthy());

    const firstRow = document.querySelector(".ws-left .phase-items .row")!;
    expect(firstRow.querySelector(".row-meta")).toBeNull();
    expect(firstRow.querySelector(".row-title .code")?.textContent).toBe("STAGE-0");
    expect(firstRow.querySelector(".row-title .text")?.textContent).toBe("想法解析与初步做法");
  });

  it("shows failure feedback for approve and keeps the gate actionable", async () => {
    const errorSpy = vi.spyOn(message, "error");
    const successSpy = vi.spyOn(message, "success");
    api.resolveGate.mockRejectedValue(new Error("关卡冲突"));
    renderWorkstation();
    await waitFor(() => expect(screen.getByRole("button", { name: "批准并推进" })).toBeTruthy(), { timeout: 10000 });
    fireEvent.click(screen.getByRole("button", { name: "批准并推进" }));
    await waitFor(() => expect(errorSpy).toHaveBeenCalled());
    expect(String(errorSpy.mock.calls[0][0])).toMatch(/关卡处理失败|关卡冲突/);
    expect(successSpy).not.toHaveBeenCalled();
    expect((screen.getByRole("button", { name: "批准并推进" }) as HTMLButtonElement).disabled).toBe(false);
  });
});

function flowNodes() {
  return Array.from(document.querySelectorAll('[data-testid="flow-node"]')).map((el) => ({
    id: el.getAttribute("data-node-id"),
    status: el.getAttribute("data-status"),
  }));
}

function flowEdges() {
  return Array.from(document.querySelectorAll('[data-testid="flow-edge"]')).map(
    (el) => `${el.getAttribute("data-source")}->${el.getAttribute("data-target")}`,
  );
}

const cards = [
  { code: "T-01", title: "骨架", role: "coder", kind: "impl", module: "M1", points: 1, depends_on: [] },
  { code: "T-02", title: "查询", role: "coder", kind: "impl", module: "M2", points: 1, depends_on: ["T-01"] },
  { code: "T-03", title: "展示", role: "coder", kind: "impl", module: "M3", points: 1, depends_on: ["T-01", "T-02"] },
];

describe("Workstation layered graph and compact summary", () => {
  it("shows the design-module graph with only declared module edges, never the PLAN stage or a fan-in", async () => {
    api.artifacts.mockResolvedValue(
      designArtifacts({
        design: {
          modules: [
            { code: "M1", name: "座位数据", sources: ["F1"] },
            { code: "M2", name: "座位查询", sources: ["F1"] },
            { code: "M3", name: "界面", sources: ["F1"], depends_on: ["M1"] },
          ],
          interfaces: [],
        },
      }),
    );
    renderWorkstation();
    await waitFor(() => expect(flowNodes()).toHaveLength(3));
    expect(flowNodes().map((n) => n.id)).toEqual(["MOD-M1", "MOD-M2", "MOD-M3"]);
    expect(flowNodes().every((n) => n.status === "awaiting")).toBe(true);
    expect(flowEdges()).toEqual(["MOD-M1->MOD-M3"]);
    expect(screen.getByTestId("graph-caption").textContent).toContain("设计模块 · 3");
    const flow = screen.getByTestId("flow");
    expect(flow.getAttribute("data-draggable")).toBe("false");
    expect(flow.getAttribute("data-connectable")).toBe("false");
    expect(document.querySelector('[data-type="layered"]')).toBeTruthy();
  });

  it("shows the real task DAG once PLAN tasks exist, using only depends_on edges", async () => {
    api.run.mockResolvedValue(designRun({ status: "active", stage: "7", gates: [] }));
    api.artifacts.mockResolvedValue(designArtifacts({ design_input_status: "plan_confirmed", plan: { tasks: cards } }));
    api.tasks.mockResolvedValue(
      cards.map((card, index) => ({ code: card.code, state: index === 0 ? "done" : "pending", revision: 1, card })),
    );
    renderWorkstation();
    await waitFor(() => expect(flowNodes().map((n) => n.id)).toEqual(["T-01", "T-02", "T-03"]));
    expect(flowEdges().sort()).toEqual(["T-01->T-02", "T-01->T-03", "T-02->T-03"]);
    expect(flowNodes().find((n) => n.id === "T-01")?.status).toBe("completed");
    expect(screen.getByTestId("graph-caption").textContent).toContain("任务依赖图 · 3");
  });

  it("renders a stopped import as an error with an empty graph, never as a success", async () => {
    api.run.mockResolvedValue(designRun({ status: "needs_input", gates: [] }));
    api.artifacts.mockResolvedValue({
      design_input_status: "needs_input",
      design_input_error_category: "missing_fields",
      design_input_missing: ["缺 A", "缺 B", "缺 C", "缺 D"],
      design_input: { title: "t", text: "x", source: { kind: "text" } },
    });
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("graph-empty").className).toContain("tone-error"));
    expect(flowNodes()).toHaveLength(0);
    await waitFor(() => expect(screen.getByTestId("run-status-line").className).toContain("tone-error"));
    expect(screen.getByTestId("design-error-hint").textContent).not.toContain("缺 D");
    expect(screen.getByRole("button", { name: /共 4 项，展开全部/ })).toBeTruthy();
  });

  it("keeps a waiting gate visually separate from a failure and always shows the stage overview", async () => {
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("run-status-line").className).toContain("tone-awaiting"));
    expect(screen.getByTestId("run-status-line").className).not.toContain("tone-error");
    expect(screen.getByTestId("stage-overview").querySelectorAll(".stage-step").length).toBeGreaterThanOrEqual(7);
    // v7：无 plan 不收前缀；图例已永久删除。
    expect(screen.queryByTestId("stage-overview-done-prefix")).toBeNull();
    expect(document.querySelector(".canvas-toolbar .legend")).toBeNull();
    expect(screen.getByTestId("mode-badge").textContent).toBe("设计规格");
    expect(screen.getByRole("separator", { name: "调整信息栏宽度" })).toBeTruthy();
  });
});

const dispatchBots = {
  items: [
    { bot_id: "bot-leader", display_name: "Alice Leader", role_template: "developer", status: "active" },
    { bot_id: "bot-a", display_name: "Member A", role_template: "developer", status: "active" },
  ],
};

const dispatchMembers = {
  items: [
    { project_id: "proj-1", bot_id: "bot-leader", role_in_project: "dev", is_leader: true },
    { project_id: "proj-1", bot_id: "bot-a", role_in_project: "dev", is_leader: false },
  ],
};

const boardTeamMembers = [
  { bot_id: "bot-leader", display_name: "Alice Leader", role_template: "developer", status: "active" as const, role_in_project: "dev", is_leader: true },
  { bot_id: "bot-a", display_name: "Member A", role_template: "developer", status: "active" as const, role_in_project: "dev", is_leader: false },
];

const memberAAssignment = {
  assignee_bot_id: "bot-a",
  assignee_display_name: "Member A",
  assigned_by_bot_id: "bot-leader",
  assigned_at: "2026-11-30T10:00:00+00:00",
  revision: 1,
};

function dispatchTasks(assignFirst = false) {
  return [
    {
      code: "T-01",
      state: "ready",
      revision: 2,
      card: { title: "骨架", role: "coder", kind: "impl", module: "M1", points: 1, depends_on: [] },
      assignment: assignFirst ? memberAAssignment : null,
    },
    {
      code: "T-02",
      state: "pending",
      revision: 1,
      card: { title: "查询", role: "coder", kind: "impl", module: "M2", points: 1, depends_on: ["T-01"] },
      assignment: null,
    },
  ];
}

function prepareTaskRun(overrides: Record<string, unknown> = {}) {
  api.run.mockResolvedValue(designRun({ origin: "discussion_plan", status: "active", stage: "7", gates: [], ...overrides }));
  api.artifacts.mockResolvedValue(designArtifacts({ design_input_status: "plan_confirmed" }));
  api.tasks.mockResolvedValue(dispatchTasks());
  api.memberships.mockResolvedValue(dispatchMembers);
  api.bots.mockResolvedValue(dispatchBots);
}

describe("Workstation dispatch on the graph (A2)", () => {
  it("shows the read-only assignee badge on task nodes only", async () => {
    api.run.mockResolvedValue(designRun({ origin: "discussion_plan", status: "active", stage: "7", gates: [] }));
    api.tasks.mockResolvedValue(dispatchTasks(true));
    renderWorkstation();
    await waitFor(() => expect(document.querySelector('[data-node-id="T-01"]')).toBeTruthy());
    expect(screen.getByTestId("graph-assignee-T-01").textContent).toContain("Member A");
    expect(screen.getByTestId("graph-assignee-T-02").textContent).toContain("未派发");
  });

  it("dispatches from the dock without leaving the graph, using the task revision", async () => {
    prepareTaskRun();
    api.assignTask.mockResolvedValue({
      code: "T-01",
      state: "ready",
      revision: 3,
      assignment: memberAAssignment,
    });
    renderWorkstation();
    await waitFor(() => expect(document.querySelector('[data-node-id="T-01"]')).toBeTruthy());

    fireEvent.click(document.querySelector('[data-node-id="T-01"]')!);
    const select = await screen.findByTestId("assignment-select-T-01");
    expect((select as HTMLSelectElement).disabled).toBe(false);
    fireEvent.change(select, { target: { value: "bot-a" } });

    await waitFor(() =>
      expect(api.assignTask).toHaveBeenCalledWith(
        "run-1",
        "T-01",
        { assignee_bot_id: "bot-a", expected_revision: 2 },
        "bot-leader",
      ),
    );
    await waitFor(() => expect(screen.getByTestId("graph-assignee-T-01").textContent).toContain("Member A"));
  });

  it("keeps the dispatch control read-only for a non-Leader and sends no write", async () => {
    prepareTaskRun();
    api.memberships.mockResolvedValue({
      items: [{ project_id: "proj-1", bot_id: "bot-a", role_in_project: "dev", is_leader: false }],
    });
    renderWorkstation();
    await waitFor(() => expect(document.querySelector('[data-node-id="T-01"]')).toBeTruthy());
    fireEvent.click(document.querySelector('[data-node-id="T-01"]')!);

    const select = await screen.findByTestId("assignment-select-T-01");
    await waitFor(() => expect((select as HTMLSelectElement).disabled).toBe(true));
    fireEvent.change(select, { target: { value: "bot-a" } });
    expect(api.assignTask).not.toHaveBeenCalled();
  });

  it("expands a work package without dispatching, and keeps packages badge-free", async () => {
    prepareTaskRun();
    api.artifacts.mockResolvedValue(
      designArtifacts({
        design_input_status: "plan_confirmed",
        plan: { tasks: dispatchTasks().map((t) => t.card), work_packages: [{ code: "W1", title: "工作包", module: "M1" }] },
      }),
    );
    api.tasks.mockResolvedValue(
      dispatchTasks().map((t) => ({ ...t, card: { ...t.card, parent: "W1" } })),
    );
    renderWorkstation();
    await waitFor(() => expect(document.querySelector('[data-node-id="W1"]')).toBeTruthy());
    expect(screen.queryByTestId("graph-assignee-W1")).toBeNull();

    fireEvent.click(document.querySelector('[data-node-id="W1"]')!);
    await waitFor(() => expect(document.querySelector('[data-node-id="T-01"]')).toBeTruthy());
    expect(screen.queryByTestId("assignment-select-T-01")).toBeNull();
    // The dock/title may still fall back to the first child, but the dispatch
    // surface must stay closed until a task node is explicitly selected.
    expect(screen.queryByTestId("dock-assignment")).toBeNull();

    const specButton = screen.queryByRole("button", { name: /^查看规格$/ });
    if (specButton) {
      fireEvent.click(specButton);
      await waitFor(() => expect(tabButton("规格").getAttribute("aria-pressed")).toBe("true"));
      expect(screen.queryByTestId("detail-assignment")).toBeNull();
      fireEvent.click(tabButton("流程图"));
      await waitFor(() => expect(document.querySelector('[data-node-id="T-01"]')).toBeTruthy());
    }

    fireEvent.click(document.querySelector('[data-node-id="T-01"]')!);
    await waitFor(() => expect(screen.getByTestId("dock-assignment")).toBeTruthy());
    expect(screen.getByTestId("assignment-select-T-01")).toBeTruthy();
  });

  it("clears dispatch and returns the node badge to 未派发", async () => {
    prepareTaskRun();
    api.tasks.mockResolvedValue(dispatchTasks(true));
    api.assignTask.mockResolvedValue({ code: "T-01", state: "ready", revision: 3, assignment: null });
    renderWorkstation();
    await waitFor(() => expect(document.querySelector('[data-node-id="T-01"]')).toBeTruthy());
    expect(screen.getByTestId("graph-assignee-T-01").textContent).toContain("Member A");

    fireEvent.click(document.querySelector('[data-node-id="T-01"]')!);
    const select = await screen.findByTestId("assignment-select-T-01");
    fireEvent.change(select, { target: { value: "" } });

    await waitFor(() =>
      expect(api.assignTask).toHaveBeenCalledWith(
        "run-1",
        "T-01",
        { assignee_bot_id: null, expected_revision: 2 },
        "bot-leader",
      ),
    );
    await waitFor(() => expect(screen.getByTestId("graph-assignee-T-01").textContent).toContain("未派发"));
  });

  it("reads a cleared assignment back from the shared tasks fixture on the board", async () => {
    let rows = dispatchTasks(true);
    api.run.mockResolvedValue(designRun({ origin: "discussion_plan", status: "active", stage: "7", gates: [] }));
    api.artifacts.mockResolvedValue(designArtifacts({ design_input_status: "plan_confirmed" }));
    api.tasks.mockImplementation(async () => rows);
    api.memberships.mockResolvedValue(dispatchMembers);
    api.bots.mockResolvedValue(dispatchBots);
    api.assignTask.mockImplementation(async () => {
      rows = [{ ...rows[0], revision: 3, assignment: null }, rows[1]];
      return { code: "T-01", state: "ready", revision: 3, assignment: null };
    });

    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("graph-assignee-T-01").textContent).toContain("Member A"));
    const taskCallsBefore = api.tasks.mock.calls.length;

    fireEvent.click(document.querySelector('[data-node-id="T-01"]')!);
    const select = await screen.findByTestId("assignment-select-T-01");
    fireEvent.change(select, { target: { value: "" } });

    await waitFor(() => expect(api.assignTask).toHaveBeenCalled());
    // refreshAll invalidates ["tasks"], so the shared fixture is re-read.
    await waitFor(() => expect(api.tasks.mock.calls.length).toBeGreaterThan(taskCallsBefore));
    await waitFor(() => expect(screen.getByTestId("graph-assignee-T-01").textContent).toContain("未派发"));

    const boardView = render(
      <TaskAssignmentBoard
        runId="run-1"
        tasks={rows.map((row) => ({
          code: row.code,
          title: row.card.title,
          role: row.card.role,
          dependsOn: row.card.depends_on,
          status: row.state,
          revision: row.revision,
          assignment: row.assignment,
        }))}
        members={boardTeamMembers}
        actorBotId="bot-leader"
        actorIsLeader
      />,
    );
    expect(within(boardView.container).getByTestId("assignment-assignee-T-01").textContent).toContain("尚未派发");
    boardView.unmount();
  });

  it("shows the same dispatch control and honesty note in the 任务 view", async () => {
    prepareTaskRun();
    renderWorkstation();
    await waitFor(() => expect(document.querySelector('[data-node-id="T-01"]')).toBeTruthy());
    fireEvent.click(document.querySelector('[data-node-id="T-01"]')!);
    await waitFor(() => expect(screen.getByTestId("dock-assignment")).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: /^详\s*情$/ }));
    await waitFor(() => expect(tabButton("任务").getAttribute("aria-pressed")).toBe("true"));
    await waitFor(() => expect(screen.getByTestId("detail-assignment")).toBeTruthy());
    const note = screen.getByTestId("assignment-semantics-note");
    expect(note.textContent).toContain("记忆");
    expect(note.textContent).toContain("密钥");
    expect(screen.getByTestId("assignment-select-T-01")).toBeTruthy();
  });

  it("reads the same assignment on the graph and on the project board", async () => {
    prepareTaskRun();
    api.tasks.mockResolvedValue(dispatchTasks(true));
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("graph-assignee-T-01").textContent).toContain("Member A"));

    const boardView = render(
      <TaskAssignmentBoard
        runId="run-1"
        tasks={[
          { code: "T-01", title: "骨架", role: "coder", dependsOn: [], status: "ready", revision: 2, assignment: memberAAssignment },
          { code: "T-02", title: "查询", role: "coder", dependsOn: ["T-01"], status: "pending", revision: 1, assignment: null },
        ]}
        members={boardTeamMembers}
        actorBotId="bot-leader"
        actorIsLeader
      />,
    );
    expect(within(boardView.container).getByTestId("assignment-assignee-T-01").textContent).toContain("Member A");
    expect(within(boardView.container).getByTestId("assignment-assignee-T-02").textContent).toContain("尚未派发");
    boardView.unmount();
  });

  it("is read-only for a static snapshot run and explains why", async () => {
    prepareTaskRun();
    renderWorkstation("/workstation/st-09182750-4271-5e8f-8228-7db27ffb26fd");
    await waitFor(() => expect(document.querySelector('[data-node-id="T-01"]')).toBeTruthy());
    fireEvent.click(document.querySelector('[data-node-id="T-01"]')!);
    const select = await screen.findByTestId("assignment-select-T-01");
    expect((select as HTMLSelectElement).disabled).toBe(true);
    expect(screen.getByTestId("assignment-readonly-note").textContent).toContain("只读快照");
    fireEvent.change(select, { target: { value: "bot-a" } });
    expect(api.assignTask).not.toHaveBeenCalled();
  });
});

describe("Workstation project repository view", () => {
  it("loads the current project's repository only when the new view opens", async () => {
    api.projectLocalRun.mockResolvedValue({
      status: "stopped", source_hash: "b".repeat(64), config_hash: "", config: null,
      logs: [], services: [], missing_env: [], analysis: null,
    });
    renderWorkstation();
    await screen.findByTestId("run-summary");
    expect(api.projectRepository).not.toHaveBeenCalled();
    fireEvent.click(tabButton("文件与 Git"));
    const panel = await screen.findByRole("region", { name: "项目文件与 Git" });
    expect(panel.tagName).toBe("SECTION");
    expect(panel.querySelector(":scope > summary")).toBeNull();
    expect(await within(panel).findByText(projectRepository.directory)).toBeTruthy();
    expect(api.projectRepository).toHaveBeenCalledWith("proj-1");
    expect(within(panel).getByText("最近准备通过")).toBeTruthy();
    expect(within(panel).getByText("initialize study room project")).toBeTruthy();
    fireEvent.click(within(panel).getByRole("button", { name: /同步项目分支/ }));
    await waitFor(() => expect(api.syncProjectRepository).toHaveBeenCalledWith("proj-1", undefined));
    await within(panel).findByRole("button", { name: /启动预览|重新启动/ });
    expect((await within(panel).findByText("高级设置")).closest("details")?.open).toBe(false);
    fireEvent.click(within(panel).getByText("高级设置"));
    fireEvent.click(within(panel).getByRole("button", { name: "准备预览环境" }));
    expect(await screen.findByRole("dialog", { name: "准备预览环境" })).toBeTruthy();
    expect(api.prepareProjectEnvironment).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
  });

  it("opens repository deep links directly without a second expand action", async () => {
    renderWorkstation("/workstation/run-1?view=repository");
    expect(await screen.findByRole("heading", { name: "项目文件与 Git" }, { timeout: 10000 })).toBeTruthy();
    expect(await screen.findByText(projectRepository.sync.sha)).toBeTruthy();
    expect(tabButton("文件与 Git").getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByTestId("flow")).toBeNull();
  }, 15000);

  it("waits for the run's project ID before requesting a repository", async () => {
    let resolveRun!: (value: unknown) => void;
    api.run.mockReturnValue(new Promise((resolve) => { resolveRun = resolve; }));
    renderWorkstation("/workstation/run-1?view=repository");
    expect(screen.getByText("正在读取项目信息…")).toBeTruthy();
    expect(api.projectRepository).not.toHaveBeenCalled();
    await act(async () => { resolveRun(designRun()); });
    expect(await screen.findByText(projectRepository.directory)).toBeTruthy();
  });

  it("shows a missing-project state without requesting an undefined repository", async () => {
    api.run.mockResolvedValue(designRun({ project_id: null }));
    renderWorkstation("/workstation/run-1?view=repository");
    expect(await screen.findByText("当前运行尚未关联项目，暂无仓库记录。")).toBeTruthy();
    expect(api.projectRepository).not.toHaveBeenCalled();
  });

  it("reports a run load failure instead of claiming the repository is missing", async () => {
    api.run.mockRejectedValue(new Error("Run unavailable"));
    renderWorkstation("/workstation/run-1?view=repository");
    expect(await screen.findByText("运行读取失败，无法获取项目仓库。")).toBeTruthy();
    expect(api.projectRepository).not.toHaveBeenCalled();
  });

  it.each([
    ["st-09182750-4271-5e8f-8228-7db27ffb26fd", "proj-1"],
    ["run-1", "st-1958d688-c67e-4ad1-a667-5e6314ab7efd"],
  ])("keeps static run/project repository records isolated (%s)", async (runId, projectId) => {
    api.run.mockResolvedValue(designRun({ id: runId, project_id: projectId }));
    renderWorkstation(`/workstation/${runId}?view=repository`);
    expect(await screen.findByText("静态项目不包含本地仓库与上传记录。")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /同步项目分支|准备项目环境/ })).toBeNull();
    expect(api.projectRepository).not.toHaveBeenCalled();
    expect(api.syncProjectRepository).not.toHaveBeenCalled();
    expect(api.prepareProjectEnvironment).not.toHaveBeenCalled();
  });
});

describe("Workstation workflow content (迁移自项目页六标签)", () => {
  it("links back to the project discussion unless the run is a static snapshot", async () => {
    prepareTaskRun();
    // 用户这条路径：讨论 run 且无 design_input → modeBadge 本应是「完整流程」。
    api.artifacts.mockResolvedValue({
      design_input_status: "plan_confirmed",
      spec: { features: [{ id: "f1" }] },
      design: { modules: [{ code: "M1", name: "模块", depends_on: [] }], interfaces: [] },
      plan: { capacity: 40, tasks: [], work_packages: [] },
    });
    const view = renderWorkstation();
    const link = await screen.findByTestId("back-to-project");
    expect(link.tagName).toBe("A");
    expect(link.getAttribute("href")).toBe("/projects/proj-1");
    expect(link.textContent).toBe("回到项目讨论");

    // v6：链接在左上角摘要头里，项目名之后、刷新之前；「完整流程」badge 被换掉。
    const head = document.querySelector<HTMLElement>(".ws-summary-head")!;
    expect(head.contains(link)).toBe(true);
    const kids = Array.from(head.children);
    expect(kids[0].classList.contains("ws-summary-name")).toBe(true);
    const refresh = screen.getByRole("button", { name: "刷新" });
    expect(kids.indexOf(link)).toBeGreaterThan(0);
    expect(kids.indexOf(refresh)).toBeGreaterThan(kids.indexOf(link));
    expect(screen.queryByTestId("mode-badge")).toBeNull();
    expect(within(head).queryByText("完整流程")).toBeNull();

    // 右侧顶栏不再有返回链接；所有视图切换都如此。
    expect(screen.getAllByTestId("back-to-project")).toHaveLength(1);
    const toolbar = document.querySelector(".canvas-toolbar")!;
    expect(toolbar.querySelector('[data-testid="back-to-project"]')).toBeNull();
    for (const label of ["流程图", "规格", "任务", "派发", "执行", "文件与 Git"]) {
      fireEvent.click(tabButton(label));
      await waitFor(() => expect(tabButton(label).getAttribute("aria-pressed")).toBe("true"));
      expect(document.querySelector(".ws-summary-head")!.contains(screen.getByTestId("back-to-project"))).toBe(true);
      expect(document.querySelector(".canvas-toolbar")!.querySelector('[data-testid="back-to-project"]')).toBeNull();
    }
    view.unmount();

    renderWorkstation("/workstation/st-09182750-4271-5e8f-8228-7db27ffb26fd");
    await waitFor(() => expect(tabButton("流程图")).toBeTruthy());
    expect(screen.queryByTestId("back-to-project")).toBeNull();
  }, 30000);

  it("keeps the 设计规格 badge alongside the back link in the summary head", async () => {
    // 默认 fixture：design_spec 入口、proj-1、非静态。
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("mode-badge").textContent).toBe("设计规格"));
    const badge = screen.getByTestId("mode-badge");
    const link = await screen.findByTestId("back-to-project");
    const head = document.querySelector<HTMLElement>(".ws-summary-head")!;
    expect(head.contains(badge)).toBe(true);
    expect(head.contains(link)).toBe(true);
    const kids = Array.from(head.children);
    expect(kids.indexOf(badge)).toBeLessThan(kids.indexOf(link));
  });

  it("keeps the retired badge and still offers the back link", async () => {
    prepareTaskRun({ read_only: true, provenance: { mode: "deepseek" } });
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("mode-badge").textContent).toBe("已下线 · 只读"));
    const link = await screen.findByTestId("back-to-project");
    expect(document.querySelector(".ws-summary-head")!.contains(link)).toBe(true);
    expect(link.getAttribute("href")).toBe("/projects/proj-1");
  });

  it("shows constraints, honest fields and an in-memory note in 任务", async () => {
    prepareTaskRun();
    api.artifacts.mockResolvedValue(
      designArtifacts({ design_input_status: "plan_confirmed", plan: { tasks: cards } }),
    );
    api.tasks.mockResolvedValue([
      {
        code: "T-01",
        state: "ready",
        revision: 1,
        card: { title: "骨架", role: "coder", depends_on: [], write_set: ["src/a.ts"], acceptance: [{ cmd: ["pytest"], pass_criteria: "通过" }] },
      },
      {
        code: "T-02",
        state: "pending",
        revision: 1,
        last_error: "上一次失败：空输入",
        prev_output: "旧产物",
        card: { title: "查询", role: "coder", depends_on: ["T-01"], write_set: ["src/b.ts"], acceptance: [{ cmd: ["pytest"], pass_criteria: "通过" }] },
      },
    ]);
    renderWorkstation();
    await waitFor(() => expect(tabButton("任务")).toBeTruthy());
    fireEvent.click(tabButton("任务"));
    await waitFor(() => expect(screen.getByTestId("task-plan-preview")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("切换任务"), { target: { value: "T-02" } });
    await waitFor(() => expect(screen.getByTestId("detail-task-code").textContent).toBe("T-02"));
    expect(screen.getByText("输入与约束")).toBeTruthy();
    expect(screen.getByText("验收标准")).toBeTruthy();
    expect(screen.getByTestId("wait-reason").textContent).not.toContain("不适用");
    expect(screen.getByText("上一次失败：空输入")).toBeTruthy();
    expect(screen.getByText("旧产物")).toBeTruthy();
    // 记忆在任务栏只读，编辑入口指向「执行」。
    expect(screen.getByText(/角色记忆的编辑在「执行」栏/)).toBeTruthy();

    const note = screen.getByLabelText("任务备注") as HTMLTextAreaElement;
    fireEvent.change(note, { target: { value: "本页备注" } });
    expect(note.value).toBe("本页备注");
    expect(note.closest("[data-testid='task-note-secondary']")?.textContent).toContain("未持久化");
    expect(api.assignTask).not.toHaveBeenCalled();
    expect(api.control).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "在规格栏查看全文" }));
    await waitFor(() => expect(tabButton("规格").getAttribute("aria-pressed")).toBe("true"));
    expect(screen.getByTestId("spec-approved")).toBeTruthy();
  }, 30000);

  it("shows a plan task heading before runtime rows exist", async () => {
    api.run.mockResolvedValue(
      designRun({
        origin: "discussion_plan",
        stage: "6",
        gates: [{ id: "gate-plan", kind: "PLAN基线确认", status: "pending", payload: {} }],
      }),
    );
    api.artifacts.mockResolvedValue(
      designArtifacts({
        design_input_status: "plan_confirmed",
        plan: {
          tasks: [
            { code: "T3", title: "接通查询和上报接口", role: "coder", depends_on: ["T1"], module: "M2" },
          ],
        },
      }),
    );
    api.tasks.mockResolvedValue([]);
    renderWorkstation();
    fireEvent.click(await screen.findByRole("button", { name: /^任务$/ }));
    const planTask = await within(screen.getByTestId("task-plan-preview")).findByRole("button", { name: /接通查询和上报接口/ });
    fireEvent.click(planTask);
    fireEvent.click(tabButton("任务"));
    expect(await screen.findByRole("heading", { name: "接通查询和上报接口" })).toBeTruthy();
    expect(screen.getByTestId("detail-task-code").textContent).toBe("T3");
    expect(screen.queryByText("任务控制")).toBeNull();
  });

  it("disables the 派发 board on a static run even for a Leader", async () => {
    prepareTaskRun();
    renderWorkstation("/workstation/st-09182750-4271-5e8f-8228-7db27ffb26fd");
    await waitFor(() => expect(tabButton("派发")).toBeTruthy());
    fireEvent.click(tabButton("派发"));
    const select = (await screen.findByTestId("assignment-select-T-01")) as HTMLSelectElement;
    expect(select.disabled).toBe(true);
    expect(screen.getAllByTestId("assignment-readonly-note")[0].textContent).toContain("只读快照");
    fireEvent.change(select, { target: { value: "bot-a" } });
    expect(api.assignTask).not.toHaveBeenCalled();
  }, 30000);

  it("collects monitor, memory, review, defects, timeline, trace and evaluation in 执行", async () => {
    prepareTaskRun();
    api.monitor.mockResolvedValue({
      generated_at: "2026-11-30T10:00:00+00:00",
      run: {
        id: "run-1",
        project_id: "proj-1",
        status: "active",
        stage: "7",
        paused: false,
        state_counts: { ready: 1 },
        total: 2,
        done: 0,
        running: 0,
        failed: 0,
        blocked: 0,
        pending: 2,
        skipped: 0,
      },
      tasks: [],
      agents: [],
      work_packages: [],
    } as any);
    api.defects.mockResolvedValue({
      items: [
        {
          defect_id: "d-1",
          run_id: "run-1",
          task_code: "T-02",
          module_id: "M1",
          related_requirement_id: null,
          detail: "空输入未覆盖",
          evidence_uris: [],
          status: "open",
          created_at: "",
          updated_at: "",
        },
      ],
    });
    renderWorkstation();
    await waitFor(() => expect(tabButton("执行")).toBeTruthy());
    fireEvent.click(tabButton("执行"));

    await waitFor(() => expect(screen.getByTestId("task-gantt")).toBeTruthy());
    await waitFor(() => expect(screen.getByTestId("run-monitor")).toBeTruthy());
    await waitFor(() => expect(screen.getByTestId("project-memory-panel")).toBeTruthy());
    expect(screen.getByTestId("discussion-review-panel")).toBeTruthy();
    expect(screen.getByTestId("defect-list")).toBeTruthy();
    expect(screen.getByTestId("exec-timeline")).toBeTruthy();
    expect(screen.getByTestId("requirement-trace-panel")).toBeTruthy();
    expect(screen.getByTestId("agent-evaluation")).toBeTruthy();

    // 缺陷定位 → 任务栏选中该任务（不再是已删除的项目页 panel-details）。
    fireEvent.click(await screen.findByTestId("defect-T-02"));
    await waitFor(() => expect(tabButton("任务").getAttribute("aria-pressed")).toBe("true"));
    expect(screen.getByTestId("task-constraints")).toBeTruthy();
  }, 30000);
});

describe("Workstation node list early-phase collapse (v5)", () => {
  function plannedDiscussionArtifacts() {
    return {
      spec: { features: [{ id: "f1" }] },
      baseline_SPEC: "1.0",
      design: {
        modules: [
          { code: "M1", name: "账号与会话服务", depends_on: [] },
          { code: "M2", name: "笔记发布与媒体管理", depends_on: ["M1"] },
        ],
        interfaces: [{ code: "I1" }],
      },
      baseline_DESIGN: "1.0",
      plan: {
        capacity: 40,
        tasks: [
          { code: "T-01", title: "实现座位查询", role: "coder", kind: "impl", module: "M1", points: 1, parent: "W1", depends_on: [] },
        ],
        work_packages: [{ code: "W1", title: "工作包", module: "M1" }],
      },
      baseline_PLAN: "1.0",
      idea_card: { approach: "demo" },
      issues: [],
      utterances: [],
    };
  }
  function plannedDiscussionRun() {
    return designRun({
      origin: "discussion_plan",
      status: "waiting",
      stage: "7",
      gates: [],
      idea: "我想做一个类似小红书的平台",
    });
  }
  function setupPlanned() {
    api.run.mockResolvedValue(plannedDiscussionRun());
    api.artifacts.mockResolvedValue(plannedDiscussionArtifacts());
    // 列表用 plan.tasks；不给 runtime 任务，避免两份任务来源混用。
    api.tasks.mockResolvedValue([]);
  }
  function dockCode() {
    return document.querySelector(".dock .dock-info .mono.muted")?.textContent;
  }
  function rowByCode(code: string, scope: ParentNode = document) {
    return Array.from(scope.querySelectorAll(".phase-items .row")).find(
      (row) => row.querySelector(".row-title .code")?.textContent === code,
    );
  }

  it("collapses completed early phases behind a summary once PLAN exists", async () => {
    setupPlanned();
    renderWorkstation();

    const early = await screen.findByTestId("node-list-early-phases");
    expect(early.hasAttribute("open")).toBe(false);
    expect(early.querySelector("summary")?.textContent).toContain("讨论与规格已完成");

    // 结构断言：phase-list 下早期 details 之后的第一个 .phase 是 Phase 3（不用全 DOM 第一行）。
    const phaseList = document.querySelector(".ws-left .phase-list")!;
    const firstVisiblePhase = Array.from(phaseList.children).find((el) => el.classList.contains("phase"))!;
    expect(firstVisiblePhase.querySelector(".phase-title")?.textContent).toBe("开发任务分解");
    const firstRow = firstVisiblePhase.querySelector(".phase-items .row")!;
    expect(firstRow.querySelector(".row-title .code")?.textContent).toBe("PLAN");
    expect(firstRow.querySelector(".row-title .text")?.textContent).toBe("任务分解与 DAG 校验");

    // 默认选中仍是 mainGraph.items[0]（W1 工作包），不是任何早期节点。
    expect(dockCode()).toBe("W1");
  });

  it("expands on demand and keeps early rows clickable, forcing open while an early item is selected", async () => {
    setupPlanned();
    renderWorkstation();

    const early = await screen.findByTestId("node-list-early-phases");
    expect(dockCode()).toBe("W1");

    fireEvent.click(early.querySelector("summary")!);
    expect(early.hasAttribute("open")).toBe(true);
    expect(within(early).getByText("想法与需求规格")).toBeTruthy();
    expect(within(early).getByText("设计规格与模块契约")).toBeTruthy();
    for (const code of ["STAGE-0", "SPEC", "DESIGN", "M1", "M2"]) {
      expect(rowByCode(code, early)).toBeTruthy();
    }

    fireEvent.click(rowByCode("SPEC", early)!);
    await waitFor(() => expect(dockCode()).toBe("SPEC"));
    expect(document.querySelector(".dock .dock-info .title")?.textContent).toBe("需求规格基线");
    expect(early.hasAttribute("open")).toBe(true);
  });

  it("does not collapse without a plan even if discussion stages look finished", async () => {
    api.run.mockResolvedValue(plannedDiscussionRun());
    const { plan: _plan, ...noPlan } = plannedDiscussionArtifacts();
    api.artifacts.mockResolvedValue(noPlan);
    api.tasks.mockResolvedValue([]);
    renderWorkstation();

    await waitFor(() => expect(document.querySelector(".ws-left .phase-items .row")).toBeTruthy());
    expect(screen.queryByTestId("node-list-early-phases")).toBeNull();
    const firstRow = document.querySelector(".ws-left .phase-items .row")!;
    expect(firstRow.querySelector(".row-title .code")?.textContent).toBe("STAGE-0");
  });

  it("does not collapse while the DESIGN baseline gate is still pending", async () => {
    api.run.mockResolvedValue(
      designRun({
        origin: "discussion_plan",
        stage: "5",
        gates: [{ id: "g", kind: "DESIGN基线确认", status: "pending", payload: {} }],
      }),
    );
    api.artifacts.mockResolvedValue(plannedDiscussionArtifacts());
    api.tasks.mockResolvedValue([]);
    renderWorkstation();

    await waitFor(() => expect(rowByCode("DESIGN")?.getAttribute("data-status")).toBe("awaiting"));
    expect(screen.queryByTestId("node-list-early-phases")).toBeNull();
    expect(screen.queryByText("讨论与规格已完成")).toBeNull();
    const designRow = rowByCode("DESIGN")!;
    expect(designRow).toBeTruthy();
    expect(designRow.getAttribute("data-status")).toBe("awaiting");
  });

  it("keeps the item count and progress denominators on the full allItems", async () => {
    setupPlanned();
    const expected = buildWorkstationItems({
      run: plannedDiscussionRun(),
      artifacts: plannedDiscussionArtifacts(),
      tasks: [],
      pendingGate: null,
      isDesignRun: false,
    });
    renderWorkstation();
    await screen.findByTestId("node-list-early-phases");

    const summary = document.querySelector(".ws-left .node-list > summary")!;
    expect(summary.textContent).toContain(`${expected.allItems.length} 项`);

    const progressItems = expected.allItems.filter((i) => i.status !== "skipped");
    const completed = progressItems.filter((i) => i.status === "completed").length;
    const percent = Math.round((completed / (progressItems.length || 1)) * 100);
    expect(document.querySelector(".ws-left")?.textContent).toContain(
      `${completed}/${progressItems.length} · ${percent}%`,
    );
  });
});

describe("Workstation stage strip and toolbar legend (v7)", () => {
  function failedPlanRun() {
    api.run.mockResolvedValue(designRun({ origin: "discussion_plan", status: "active", stage: "7", gates: [] }));
    api.artifacts.mockResolvedValue({
      spec: { features: [{ id: "f1" }] },
      baseline_SPEC: "1.0",
      design: { modules: [{ code: "M1", name: "账号与会话服务", depends_on: [] }], interfaces: [] },
      baseline_DESIGN: "1.0",
      plan: {
        capacity: 40,
        tasks: [{ code: "T-01", title: "实现座位查询", role: "coder", kind: "impl", module: "M1", points: 1, parent: "W1", depends_on: [] }],
        work_packages: [{ code: "W1", title: "工程基座", module: "M1" }],
      },
      baseline_PLAN: "1.0",
    });
    api.tasks.mockResolvedValue([
      { code: "T-01", state: "failed", revision: 1, card: { code: "T-01", title: "实现座位查询", parent: "W1", depends_on: [] } },
    ]);
  }

  it("replaces the completed prefix with a short summary and removes the toolbar legend", async () => {
    failedPlanRun();
    renderWorkstation();

    const prefix = await screen.findByTestId("stage-overview-done-prefix");
    expect(prefix.textContent).toBe("前段已完成");
    expect(prefix.tagName).not.toBe("BUTTON");
    expect(prefix.classList.contains("stage-step")).toBe(false);
    expect(prefix.getAttribute("title")).toContain("想法：已完成");
    expect(prefix.getAttribute("title")).toContain("讨论：已完成");
    expect(prefix.getAttribute("title")).toContain("SPEC：已完成");
    expect(prefix.getAttribute("title")).toContain("DESIGN：已完成");
    expect(prefix.getAttribute("title")).toContain("PLAN：已完成");

    const strip = screen.getByTestId("stage-overview");
    const steps = Array.from(strip.querySelectorAll(".stage-step"));
    expect(steps.map((s) => s.querySelector(".stage-label")?.textContent)).toEqual(["执行", "验收"]);
    expect(steps[0].classList.contains("current")).toBe(true);
    expect(steps[0].getAttribute("aria-current")).toBe("step");
    // v8：执行段带 error 任务数；状态行不再报「N 个任务需要处理」。
    expect(steps[0].querySelector(".stage-state")?.textContent).toBe("失败/需处理 · 1");
    expect(steps[0].getAttribute("title")).toContain("0/1");
    expect(screen.getByTestId("run-status-line").textContent).not.toContain("需要处理");
    expect(steps[1].querySelector(".stage-state")?.textContent).toBe("待开始");

    // caption 与图例：caption 仍在且按现有规则含「工作包」；toolbar 图例已删。
    expect(screen.getByTestId("graph-caption").textContent).toContain("工作包");
    expect(document.querySelector(".canvas-toolbar .legend")).toBeNull();
    const toolbar = document.querySelector<HTMLElement>(".canvas-toolbar")!;
    expect(within(toolbar).queryByText("待开始")).toBeNull();
    expect(within(toolbar).queryByText("失败/需处理")).toBeNull();

    // 点开工作包后 ← 全部工作包 仍在，点它回工作包总图。
    fireEvent.click(document.querySelector('[data-node-id="W1"]')!);
    await waitFor(() => expect(screen.getByRole("button", { name: "← 全部工作包" })).toBeTruthy());
    expect(screen.getByTestId("graph-caption").textContent).toContain("子任务");
    fireEvent.click(screen.getByRole("button", { name: "← 全部工作包" }));
    await waitFor(() => expect(document.querySelector('[data-node-id="W1"]')).toBeTruthy());
    expect(screen.getByTestId("stage-overview-done-prefix").textContent).toBe("前段已完成");

    // 其它视图没有阶段条和图例，仓库记录也不重复流程图状态。
    for (const label of ["规格", "任务", "派发", "执行", "文件与 Git"]) {
      fireEvent.click(tabButton(label));
      await waitFor(() => expect(tabButton(label).getAttribute("aria-pressed")).toBe("true"));
      expect(screen.queryByTestId("stage-overview")).toBeNull();
      expect(document.querySelector(".canvas-toolbar .legend")).toBeNull();
    }
    expect(chipLabels()).toEqual(["流程图", "规格", "任务", "派发", "执行", "文件与 Git"]);
  }, 30000);

  it("keeps seven full steps without a plan and never restores the legend", async () => {
    // 默认 fixture：design_spec、stage 5、无 plan。
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("stage-overview").querySelectorAll(".stage-step").length).toBeGreaterThanOrEqual(7));
    expect(screen.queryByTestId("stage-overview-done-prefix")).toBeNull();
    expect(document.querySelector(".canvas-toolbar .legend")).toBeNull();
  });

  it("counts every error task on the execution step, not just failed ones", async () => {
    failedPlanRun();
    api.tasks.mockResolvedValue([
      { code: "T-01", state: "failed", revision: 1, card: { code: "T-01", title: "实现座位查询", parent: "W1", depends_on: [] } },
      { code: "T-02", state: "needs_human", revision: 1, card: { code: "T-02", title: "人工确认", parent: "W1", depends_on: [] } },
      { code: "T-03", state: "blocked", revision: 1, card: { code: "T-03", title: "被阻塞", parent: "W1", depends_on: [] } },
    ]);
    renderWorkstation();
    await screen.findByTestId("stage-overview-done-prefix");
    await waitFor(() => {
      const steps = Array.from(screen.getByTestId("stage-overview").querySelectorAll(".stage-step"));
      const exec = steps.find((s) => s.querySelector(".stage-label")?.textContent === "执行");
      expect(exec?.querySelector(".stage-state")?.textContent).toBe("失败/需处理 · 3");
    });
    expect(screen.getByTestId("run-status-line").textContent).not.toContain("需要处理");
  });

  it("does not append a zero count when no task is in error", async () => {
    // 默认 fixture 无任务：执行段是 待开始，不得出现 · 0。
    renderWorkstation();
    await waitFor(() => expect(screen.getByTestId("stage-overview").querySelectorAll(".stage-step").length).toBeGreaterThanOrEqual(7));
    const steps = Array.from(screen.getByTestId("stage-overview").querySelectorAll(".stage-step"));
    const exec = steps.find((s) => s.querySelector(".stage-label")?.textContent === "执行")!;
    expect(exec.querySelector(".stage-state")?.textContent).toBe("待开始");
    expect(exec.querySelector(".stage-state")?.textContent).not.toContain("·");
  });
});

function RunSwitcher() {
  const navigate = useNavigate();
  return (
    <button data-testid="goto-run-2" onClick={() => navigate("/workstation/run-2")}>
      切换运行
    </button>
  );
}

describe("Workstation rework run-scoped selection", () => {
  function localRevisionFixture(kind = "PLAN基线确认") {
    const problem = { problem_id: "P-local", run_id: "run-1", project_id: "proj-1", workflow_state: "needs_decision",
      kind: "plan_gap", severity: "major", title: "测试文件缺失", detail: "补齐行为验收", source_refs: [{ kind: "task", id: "T-01" }],
      evidence_refs: [], route_plan: {}, revision: 1, legacy_unbound: false };
    api.run.mockResolvedValue(designRun({ gates: [{ id: "G-local", kind, status: "pending", payload: {
      task: "T-01", candidate_id: kind === "PLAN基线确认" ? "C-local" : undefined,
    } }] }));
    api.artifacts.mockResolvedValue(designArtifacts({ workflow_candidates: { "C-local": { mode: "task_revision", rework_problem_id: "P-local" } } }));
    api.reworks.mockResolvedValue({ items: [problem], counts: { needs_decision: 1 } });
    api.rework.mockResolvedValue({ problem, diagnoses: [], decisions: [], executions: [], verifications: [], blockers: [] });
    const preview = { problem, plan: { route: "plan_rework" }, plan_changes: [{ task_code: "T-01", title: "业务任务", before: [], after: [],
      added: [], removed: [], reason: "补齐测试", field_changes: [{ field: "write_set", before: ["src/a.js"], after: ["src/a.js", "tests/a.test.js"] }] }],
      candidate: { candidate_id: "C-local", status: "pending", gate_id: "G-local", gate_status: "pending", run_revision: 1 } };
    api.reworkPreview.mockResolvedValue(preview);
    return preview;
  }

  it.each(["重排提案", "PLAN基线确认"])("opens the task diff instead of globally advancing %s", async (kind) => {
    localRevisionFixture(kind);
    renderWorkstation();
    fireEvent.click(await screen.findByRole("button", { name: "查看局部修订" }, { timeout: 5000 }));
    await waitFor(() => expect(sessionStorage.getItem("hexagraph:rework:selected:run-1")).toBe("P-local"));
    expect(screen.getByTestId("exec-tab")).toBeTruthy();
    const dialog = screen.getByRole("dialog", { name: "局部修订审查" });
    expect(await within(dialog).findByText("局部任务修订：1 个任务需确认修改")).toBeTruthy();
    expect(api.resolveGate).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "批准并推进" })).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "局部修订审查" })).toBeNull());
  });

  it("opens immediately while loading and shows a retryable preview error", async () => {
    const preview = localRevisionFixture();
    let rejectPreview: (error: Error) => void = () => {};
    const pending = new Promise((_resolve, reject) => { rejectPreview = reject; });
    api.reworkPreview.mockReturnValue(pending);
    renderWorkstation();
    fireEvent.click(await screen.findByRole("button", { name: "查看局部修订" }, { timeout: 5000 }));
    const dialog = screen.getByRole("dialog", { name: "局部修订审查" });
    expect(within(dialog).getByRole("status").textContent).toContain("正在加载局部修订差异");
    await act(async () => rejectPreview(new Error("读取超时")));
    expect(await within(dialog).findByText("修订差异读取失败：读取超时")).toBeTruthy();
    api.reworkPreview.mockResolvedValue(preview);
    fireEvent.click(within(dialog).getByRole("button", { name: "重试读取" }));
    expect(await within(dialog).findByText("局部任务修订：1 个任务需确认修改")).toBeTruthy();
    expect(api.resolveGate).not.toHaveBeenCalled();
  });

  it("opens the current task revision when an old recovered code problem is returned first", async () => {
    const preview = localRevisionFixture("重排提案");
    const current = { ...preview.problem, created_at: "2026-12-11T22:26:11+08:00", updated_at: "2026-12-11T22:26:11+08:00" };
    const old = { ...current, problem_id: "P-old-code", kind: "implementation_defect", workflow_state: "fixing", revision: 4,
      created_at: "2026-12-11T20:00:00+08:00", updated_at: "2026-12-11T23:00:00+08:00" };
    api.reworks.mockResolvedValue({ items: [old, current], counts: { needs_decision: 1, fixing: 1 } });
    api.run.mockResolvedValue(designRun({ gates: [{ id: "G-local", kind: "重排提案", status: "pending", payload: { task: "T-01", local_revision_required: true } }] }));
    api.reworkPreview.mockImplementation(async (id: string) => id === "P-local"
      ? { ...preview, problem: current, candidate: null }
      : { problem: old, plan: { route: "task_repair", rule_id: "R-CODE" } });
    renderWorkstation();
    fireEvent.click(await screen.findByRole("button", { name: "查看局部修订" }, { timeout: 5000 }));
    const dialog = screen.getByRole("dialog", { name: "局部修订审查" });
    const generate = await within(dialog).findByRole("button", { name: "生成修订计划候选" }, { timeout: 5000 });
    expect((generate as HTMLButtonElement).disabled).toBe(false);
    expect(within(dialog).queryByRole("button", { name: "无需重复批准" })).toBeNull();
    expect(sessionStorage.getItem("hexagraph:rework:selected:run-1")).toBe("P-local");
    expect(api.decideRework).not.toHaveBeenCalled();
  });

  it("corrects a wrong local proposal in the normal page, explicitly selects a pending gap and shows both changes before approval", async () => {
    const preview = localRevisionFixture("重排提案");
    const noCandidate = {
      ...preview,
      candidate: null,
      plan_changes: [{
        ...preview.plan_changes[0],
        field_changes: [
          { field: "description", before: "原始说明", after: "错误提案说明" },
          { field: "write_set", before: ["src/a.js"], after: ["src/a.js"] },
        ],
      }],
      revision_options: {
        cards: {
          "T-01": {
            expected_card_hash: "a".repeat(64),
            card: { code: "T-01", title: "业务任务", description: "原始说明", write_set: ["src/a.js"],
              acceptance: [{ cmd: ["node", "--check", "src/a.js"] }] },
            missing_paths: ["tests/a.test.js"],
          },
          "T-05": {
            expected_card_hash: "b".repeat(64),
            card: { code: "T-05", title: "页面任务", description: "原始页面说明", write_set: ["src/page.js"],
              acceptance: [{ cmd: ["node", "--check", "src/page.js"] }] },
            missing_paths: ["tests/page.test.js"],
          },
        },
        pending_gap_candidates: [{
          task_code: "T-05", title: "页面任务", expected_card_hash: "b".repeat(64),
          description: "原始页面说明", write_set: ["src/page.js"],
          acceptance: [{ cmd: ["node", "--check", "src/page.js"] }], missing_paths: ["tests/page.test.js"],
        }],
      },
    };
    api.reworkPreview.mockResolvedValue(noCandidate);
    api.decideRework.mockImplementation(async () => {
      api.reworkPreview.mockResolvedValue({
        ...preview,
        plan_changes: [
          preview.plan_changes[0],
          { task_code: "T-05", title: "页面任务", before: [], after: [], added: [], removed: [], reason: "补齐页面测试",
            field_changes: [{ field: "description", before: "原始页面说明", after: "页面说明补充" },
              { field: "write_set", before: ["src/page.js"], after: ["src/page.js", "tests/page.test.js"] }] },
        ],
        candidate: { candidate_id: "C-new", status: "pending", gate_id: "G-new", gate_status: "pending", run_revision: 2 },
      });
      return {};
    });
    renderWorkstation();
    fireEvent.click(await screen.findByRole("button", { name: "查看局部修订" }, { timeout: 5000 }));
    const dialog = screen.getByRole("dialog", { name: "局部修订审查" });
    expect(await within(dialog).findByTestId("task-revision-editor", {}, { timeout: 5000 })).toBeTruthy();
    fireEvent.click(within(dialog).getByTestId("revision-gap-paths-T-01").querySelector("button")!);
    fireEvent.change(within(dialog).getByTestId("revision-description-T-01"), { target: { value: "保留原契约并创建 tests/a.test.js" } });
    expect(within(dialog).queryByTestId("revision-description-T-05")).toBeNull();
    fireEvent.click(within(dialog).getByTestId("select-gap-T-05"));
    fireEvent.change(within(dialog).getByTestId("revision-description-T-05"), { target: { value: "页面说明补充并创建 tests/page.test.js" } });
    fireEvent.click(within(dialog).getByTestId("submit-task-revision-editor"));
    await waitFor(() => expect(api.decideRework).toHaveBeenCalledWith("P-local", expect.objectContaining({
      decision: "approve", expected_revision: 1, selected_gap_tasks: ["T-05"],
      task_revision_patches: [
        expect.objectContaining({ task_code: "T-01", expected_card_hash: "a".repeat(64),
          description: "保留原契约并创建 tests/a.test.js", write_set: ["src/a.js", "tests/a.test.js"] }),
        expect.objectContaining({ task_code: "T-05", expected_card_hash: "b".repeat(64),
          description: "页面说明补充并创建 tests/page.test.js", write_set: ["src/page.js", "tests/page.test.js"] }),
      ],
    }), "owner"));
    const patches = api.decideRework.mock.calls[0][1].task_revision_patches;
    expect(patches.every((patch: any) => !("acceptance" in patch))).toBe(true);
    expect(await within(dialog).findByText("局部任务修订：2 个任务需确认修改", {}, { timeout: 5000 })).toBeTruthy();
    expect(within(dialog).getByText(/涉及任务：T-01、T-05/)).toBeTruthy();
    expect(within(dialog).queryByTestId("task-revision-editor")).toBeNull();
    expect(within(dialog).getByTestId("approve-rework-plan")).toBeTruthy();
  });

  it("shows an approval rejection next to the action and never claims success", async () => {
    localRevisionFixture();
    api.resolveGate.mockRejectedValue(new Error("版本冲突，请刷新"));
    renderWorkstation();
    fireEvent.click(await screen.findByRole("button", { name: "查看局部修订" }, { timeout: 5000 }));
    const dialog = screen.getByRole("dialog", { name: "局部修订审查" });
    fireEvent.click(await within(dialog).findByTestId("approve-rework-plan"));
    expect(await within(dialog).findByText("操作未完成：版本冲突，请刷新")).toBeTruthy();
    expect(within(dialog).queryByText("审批成功：新计划已批准并生效")).toBeNull();
  });

  it("uses current code diagnosis in the modal, keeping approval and execution separate from an old PLAN candidate", async () => {
    const old = localRevisionFixture();
    const problem = { ...old.problem, kind: "implementation_defect", detail: "导出内容遗漏记录", revision: 4 };
    const preview = { ...old, problem, plan: { route: "task_repair", reason: "同基线修复导出结果", rule_id: "R-CODE" },
      diagnosis: { facts: ["真实行为验收未通过"], unknowns: [] },
      candidate: { ...old.candidate, status: "adopted" } };
    api.reworkPreview.mockResolvedValue(preview);
    api.decideRework.mockImplementation(async () => {
      api.reworkPreview.mockResolvedValue({ ...preview, problem: { ...problem, workflow_state: "planned", latest_decision_id: "D-code", revision: 5 } });
      return {};
    });
    renderWorkstation();
    fireEvent.click(await screen.findByRole("button", { name: "查看局部修订" }, { timeout: 5000 }));
    const dialog = screen.getByRole("dialog", { name: "局部修订审查" });
    expect(await within(dialog).findByText("人工备注（选填）")).toBeTruthy();
    expect(within(dialog).getByTestId("agent-revision-reason").textContent).toContain("真实行为验收未通过");
    expect(within(dialog).queryByText(/生成修订计划候选/)).toBeNull();
    expect(within(dialog).queryByTestId("rework-plan-diff")).toBeNull();
    expect(within(dialog).queryByTestId("continue-after-rework-approval")).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: "批准路线" }));
    await waitFor(() => expect(api.decideRework).toHaveBeenCalledWith("P-local", {
      decision: "approve", reason: "当前诊断与处理依据：\n同基线修复导出结果\n\n诊断事实：\n真实行为验收未通过\n\n导出内容遗漏记录", expected_revision: 4,
    }, "owner"));
    expect(api.executeRework).not.toHaveBeenCalled();
    expect(await within(dialog).findByTestId("rework-approved-status")).toBeTruthy();
    expect((within(dialog).getByRole("button", { name: "路线已批准" }) as HTMLButtonElement).disabled).toBe(true);
    await waitFor(() => expect((within(dialog).getByTestId("rework-execute") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(within(dialog).getByTestId("rework-execute"));
    await waitFor(() => expect(api.executeRework).toHaveBeenCalledWith("P-local", {
      expected_revision: 5, idempotency_key: "execute-P-local-5",
    }, "owner"));
    expect(api.resolveGate).not.toHaveBeenCalled();
  });

  it("does not copy the previous run's selected problem into the next run", async () => {
    const problem = {
      problem_id: "P-1",
      run_id: "run-1",
      project_id: "proj-1",
      workflow_state: "reported",
      kind: "unknown",
      severity: "major",
      title: "字段错误",
      detail: "字段错误",
      source_refs: [{ kind: "task", id: "T-01" }],
      evidence_refs: [],
      route_plan: {},
      revision: 1,
      legacy_unbound: false,
    };
    api.run.mockImplementation((id: string) => Promise.resolve(designRun({ id })));
    api.reworks.mockImplementation((runId: string) =>
      Promise.resolve(
        runId === "run-1"
          ? { items: [problem], counts: { reported: 1 } }
          : { items: [], counts: {} },
      ),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    clients.add(client);
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/workstation/run-1"]}>
          <Routes>
            <Route
              path="/workstation/:id?"
              element={
                <>
                  <RunSwitcher />
                  <Workstation />
                </>
              }
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "执行" }));
    fireEvent.click(await screen.findByTestId("rework-P-1"));
    await waitFor(() =>
      expect(sessionStorage.getItem("hexagraph:rework:selected:run-1")).toBe("P-1"),
    );
    fireEvent.click(screen.getByTestId("goto-run-2"));
    await waitFor(() =>
      expect(sessionStorage.getItem("hexagraph:rework:selected:run-2")).toBeNull(),
    );
    expect(sessionStorage.getItem("hexagraph:rework:selected:run-1")).toBe("P-1");
  });
});
