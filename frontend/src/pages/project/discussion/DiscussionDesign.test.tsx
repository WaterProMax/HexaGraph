import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { DiscussionDesign } from "./DiscussionDesign";

const apiMock = vi.hoisted(() => ({
  designDiscussion: vi.fn(),
  run: vi.fn(),
  resolveGate: vi.fn(),
}));

vi.mock("../../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../api/client")>();
  return { ...actual, api: { ...actual.api, ...apiMock } };
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

function snapshot(status: "running" | "failed" | "blocked" | "awaiting_confirmation", attempt: number) {
  return {
    status: status === "failed" ? "stopped" : "active",
    gates: [],
    workflow: {
      stage: status === "failed" ? "blocked" : "designing",
      design_progress: {
        status,
        step: "architect",
        attempt,
        message: status === "failed" ? "旧轮次结构失败" : "架构师正在生成设计规格",
        reviews: [],
      },
    },
  };
}

function renderDesign(onApproved = vi.fn()) {
  return render(
    <MemoryRouter>
      <DiscussionDesign
        sessionId="s1"
        actorBotId="leader"
        runIdHint="run-1"
        onApproved={onApproved}
        onViewFull={vi.fn()}
        onStateChange={vi.fn()}
      />
    </MemoryRouter>,
  );
}

async function flush() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("DiscussionDesign request ordering", () => {
  it("refreshes a blocked review after its CR was handled in the workstation", async () => {
    vi.useFakeTimers();
    const failed = snapshot("failed", 1);
    failed.workflow.design_progress.message = "变更已批准，但文档重写未通过检查";
    apiMock.designDiscussion.mockResolvedValue({ run_id: "run-1", attempt: 1, started: false });
    apiMock.run.mockResolvedValueOnce(snapshot("blocked", 1)).mockResolvedValue(failed);
    renderDesign();
    await flush();
    expect(screen.getByText("去工作台处理")).toBeTruthy();

    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(screen.queryByText("去工作台处理")).toBeNull();
    expect(screen.getByText("变更已批准，但文档重写未通过检查")).toBeTruthy();
    expect(screen.getByRole("button", { name: "重新生成设计规格" })).toBeTruthy();
    expect(apiMock.designDiscussion).toHaveBeenCalledTimes(1);

    const reads = apiMock.run.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(apiMock.run).toHaveBeenCalledTimes(reads);
  });

  it.each(["blocked", "awaiting_confirmation"] as const)(
    "refreshes the parent once when a %s design is approved elsewhere",
    async (status) => {
      vi.useFakeTimers();
      const onApproved = vi.fn();
      const approved = snapshot(status, 1);
      Object.assign(approved.workflow, { design_approved: true, stage: "planning" });
      apiMock.designDiscussion.mockResolvedValue({ run_id: "run-1", attempt: 1, started: false });
      apiMock.run.mockResolvedValueOnce(snapshot(status, 1)).mockResolvedValue(approved);
      renderDesign(onApproved);
      await flush();
      expect(onApproved).not.toHaveBeenCalled();

      await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
      expect(onApproved).toHaveBeenCalledTimes(1);
      expect(screen.queryByTestId("disc-design-failure")).toBeNull();
      expect(screen.getByText("设计已确认")).toBeTruthy();
      await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
      expect(onApproved).toHaveBeenCalledTimes(1);
      expect(apiMock.run).toHaveBeenCalledTimes(2);
      expect(apiMock.designDiscussion).toHaveBeenCalledTimes(1);
    },
  );

  it("shows structured design diagnostics, attempt and rework counts on failure", async () => {
    const failed = snapshot("failed", 2);
    Object.assign(failed.workflow.design_progress, {
      message: "模块依赖成环: M1 -> M3 -> M1",
      errors: ["模块依赖成环: M1 -> M3 -> M1"],
      rework_used: 2,
      max_rewrites: 2,
      diagnostics: [
        {
          code: "module_cycle",
          category: "dependency",
          message: "模块依赖成环: M1 -> M3 -> M1",
          object: "M1,M3",
          field_path: "modules[].depends_on",
          evidence: ["环路: M1 -> M3 -> M1", "相关接口: C1, C2"],
          constraint: "模块构建依赖必须是有向无环图",
        },
      ],
    });
    apiMock.designDiscussion.mockResolvedValue({ run_id: "run-1", attempt: 2, started: false });
    apiMock.run.mockResolvedValue(failed);
    renderDesign();
    await flush();
    expect(screen.getByTestId("disc-design-workspace").textContent).toContain("第 2 次尝试");
    expect(screen.getByTestId("disc-design-workspace").textContent).toContain("定向返修 2/2");
    const diagnostics = screen.getByTestId("disc-design-diagnostics");
    expect(diagnostics.textContent).toContain("M1,M3");
    expect(diagnostics.textContent).toContain("M1 -> M3 -> M1");
    expect(diagnostics.textContent).toContain("C1, C2");
    expect(screen.getByRole("button", { name: "重新生成设计规格" })).toBeTruthy();
  });

  it("ignores an old failed poll that arrives after the new attempt", async () => {
    vi.useFakeTimers();
    const oldPoll = deferred<ReturnType<typeof snapshot>>();
    apiMock.designDiscussion
      .mockResolvedValueOnce({ run_id: "run-1", status: "running", attempt: 1, started: false })
      .mockResolvedValueOnce({ run_id: "run-1", status: "running", attempt: 2, started: true });
    apiMock.run
      .mockResolvedValueOnce(snapshot("running", 1))
      .mockImplementationOnce(() => oldPoll.promise)
      .mockResolvedValue(snapshot("running", 2));
    renderDesign();
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByTestId("disc-design-workspace").textContent).toContain("第 1 次尝试");

    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(apiMock.run).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole("button", { name: "中断并重试" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByTestId("disc-design-workspace").textContent).toContain("第 2 次尝试");

    await act(async () => { oldPoll.resolve(snapshot("failed", 1)); await Promise.resolve(); });
    expect(screen.queryByTestId("disc-design-failure")).toBeNull();
    expect(screen.getByTestId("disc-design-workspace").textContent).toContain("第 2 次尝试");
    expect(screen.getByTestId("disc-design-workspace").getAttribute("data-status")).toBe("running");
  });

  it("treats an initial read failure as unknown and reloads without retrying generation", async () => {
    apiMock.designDiscussion.mockResolvedValue({ run_id: "run-1", status: "running", attempt: 1, started: true });
    apiMock.run.mockRejectedValueOnce(new Error("网络暂时不可用")).mockResolvedValue(snapshot("running", 1));
    renderDesign();
    await flush();

    expect(screen.getByTestId("disc-design-request-error").textContent).toContain("网络暂时不可用");
    expect(screen.getByTestId("disc-design-workspace").getAttribute("data-status")).toBe("unknown");
    expect(screen.queryByTestId("disc-design-failure")).toBeNull();
    expect(screen.queryByRole("button", { name: "重新生成设计规格" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "重新读取状态" }));
    await flush();
    expect(screen.getByTestId("disc-design-workspace").getAttribute("data-status")).toBe("running");
    expect(apiMock.designDiscussion).toHaveBeenNthCalledWith(1, "s1", "leader");
    expect(apiMock.designDiscussion).toHaveBeenNthCalledWith(2, "s1", "leader");
    expect(apiMock.designDiscussion).not.toHaveBeenCalledWith("s1", "leader", { retry: true });
  });

  it("keeps the running state when an interrupt request itself fails", async () => {
    apiMock.designDiscussion
      .mockResolvedValueOnce({ run_id: "run-1", status: "running", attempt: 1, started: false })
      .mockRejectedValueOnce(new Error("重试请求未送达"));
    apiMock.run.mockResolvedValue(snapshot("running", 1));
    renderDesign();
    await flush();

    fireEvent.click(screen.getByRole("button", { name: "中断并重试" }));
    await flush();
    expect(screen.getByTestId("disc-design-request-error").textContent).toContain("重试请求未送达");
    expect(screen.getByTestId("disc-design-workspace").getAttribute("data-status")).toBe("running");
    expect(screen.queryByTestId("disc-design-failure")).toBeNull();
  });

  it("restarts polling after a successful retry POST even if the follow-up GET fails", async () => {
    vi.useFakeTimers();
    apiMock.designDiscussion
      .mockResolvedValueOnce({ run_id: "run-1", status: "running", attempt: 1, started: false })
      .mockResolvedValueOnce({ run_id: "run-1", status: "running", attempt: 2, started: true });
    apiMock.run
      .mockResolvedValueOnce(snapshot("running", 1))
      .mockRejectedValueOnce(new Error("状态读取失败"))
      .mockResolvedValue(snapshot("running", 2));

    renderDesign();
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByTestId("disc-design-workspace").textContent).toContain("第 1 次尝试");

    fireEvent.click(screen.getByRole("button", { name: "中断并重试" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(apiMock.designDiscussion).toHaveBeenLastCalledWith("s1", "leader", { retry: true });
    expect(screen.getByTestId("disc-design-request-error").textContent).toContain("状态读取失败");
    expect(screen.getByTestId("disc-design-workspace").getAttribute("data-status")).toBe("running");

    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(screen.getByTestId("disc-design-workspace").textContent).toContain("第 2 次尝试");
    expect(screen.queryByTestId("disc-design-request-error")).toBeNull();
  });
});
