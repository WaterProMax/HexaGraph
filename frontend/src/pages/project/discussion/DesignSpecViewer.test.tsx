import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DesignSpecViewer } from "./DesignSpecViewer";

const apiMock = vi.hoisted(() => ({ run: vi.fn(), artifacts: vi.fn() }));

vi.mock("../../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../api/client")>();
  return { ...actual, api: { ...actual.api, ...apiMock } };
});

const DESIGN_RUN = {
  id: "design-run",
  artifacts: {
    design: {
      chapters: ["总体结构", "模块划分"],
      modules: [
        {
          code: "M1",
          name: "座位查询",
          responsibility: "返回空闲座位",
          sources: ["F1"],
          provides: ["C1"],
          depends_on: [],
          data: [],
        },
        { code: "M2", name: "学生端页面", responsibility: "展示座位", sources: ["F1"], depends_on: ["M1"] },
      ],
      interfaces: [
        {
          code: "C1",
          provider: "M1",
          consumers: ["M2"],
          inputs: [{ name: "floor", type: "string", required: true, description: "楼层" }],
          outputs: [{ name: "seats", type: "array", required: true, description: "" }],
          errors: ["座位不存在"],
        },
      ],
      data: [{ code: "D1", name: "座位表", note: "按楼层索引" }],
      decisions: [{ code: "A1", title: "采用轮询", reason: "实现简单" }],
      contingencies: [{ code: "E1", text: "数据过期时提示刷新" }],
      appendix: "附录正文",
    },
    design_reviews: [
      { reviewer: "架构", dimension: "架构一致性", score: 5, opinions: [] },
      { reviewer: "质量", dimension: "实现质量", score: 4, opinions: [] },
    ],
  },
};

// 真实 GET /runs/:id 形状（routes.py _run_view + workflow）：不含 artifacts。
const RUN_VIEW = {
  id: "design-run",
  project_id: "p1",
  status: "waiting",
  stage: "7",
  revision: 2,
  paused: false,
  idea: "",
  gates: [],
  event_count: 0,
  origin: "idea",
  provenance: {},
  read_only: false,
  retired_mode: "",
  retired_message: "",
  workflow: {},
};

function renderViewer(overrides: Partial<{ open: boolean; runId: string; status?: string; onClose: () => void }> = {}) {
  const props = { open: true, runId: "design-run", onClose: vi.fn(), ...overrides };
  render(<DesignSpecViewer {...props} />);
  return props;
}

beforeEach(() => {
  vi.clearAllMocks();
  apiMock.run.mockResolvedValue(RUN_VIEW);
  apiMock.artifacts.mockResolvedValue(DESIGN_RUN.artifacts);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("DesignSpecViewer", () => {
  it("renders modules, interfaces, object summaries and reviews from the run snapshot", async () => {
    renderViewer();

    const dialog = await screen.findByTestId("disc-design-spec-dialog");
    expect(within(dialog).getByRole("heading", { name: "设计规格" })).toBeTruthy();
    expect(apiMock.artifacts).toHaveBeenCalledWith("design-run");

    // 模块：code / name / responsibility 必有，已知字段如实附注。
    expect(within(dialog).getByText("座位查询")).toBeTruthy();
    expect(within(dialog).getByText("学生端页面")).toBeTruthy();
    expect(within(dialog).getByText("返回空闲座位")).toBeTruthy();
    expect(within(dialog).getByText("M1")).toBeTruthy();
    expect(within(dialog).getAllByText(/来源：F1/).length).toBe(2);
    expect(within(dialog).getByText(/依赖：M1/)).toBeTruthy();

    // 接口：code / provider / consumers + DataField 可读摘要。
    expect(within(dialog).getByText("C1")).toBeTruthy();
    expect(within(dialog).getByText(/M1 → M2/)).toBeTruthy();
    expect(within(dialog).getByText(/floor: string/)).toBeTruthy();
    expect(within(dialog).getByText(/座位不存在/)).toBeTruthy();

    // 对象数组做键值摘要，不整段 JSON 糊弹窗。
    expect(within(dialog).getByText(/采用轮询/)).toBeTruthy();
    expect(within(dialog).getByText(/数据过期时提示刷新/)).toBeTruthy();
    expect(within(dialog).getByText(/按楼层索引/)).toBeTruthy();
    expect(dialog.textContent).not.toContain('{"');

    // 章节与附录有数据才显示；评审沿用现有口径。
    expect(within(dialog).getByText("总体结构")).toBeTruthy();
    expect(within(dialog).getByText("附录正文")).toBeTruthy();
    expect(within(dialog).getByText(/架构 5 分/)).toBeTruthy();
    expect(within(dialog).getByText(/质量 4 分/)).toBeTruthy();

    // 绝不出现需求规格正文或需求规格标题。
    expect(within(dialog).queryByText("需求规格")).toBeNull();
    expect(within(dialog).queryByText("完整规格")).toBeNull();
    expect(within(dialog).queryByText("原始需求")).toBeNull();
  });

  it("hides empty sections instead of inventing headings", async () => {
    apiMock.artifacts.mockResolvedValue({
      design: {
        modules: [{ code: "M1", name: "座位查询", responsibility: "返回空闲座位", sources: ["F1"] }],
      },
    });
    renderViewer();

    const dialog = await screen.findByTestId("disc-design-spec-dialog");
    await waitFor(() => expect(within(dialog).getByText("座位查询")).toBeTruthy());
    expect(within(dialog).queryByText("章节")).toBeNull();
    expect(within(dialog).queryByText("附录")).toBeNull();
    expect(within(dialog).queryByText("接口")).toBeNull();
    expect(within(dialog).queryByText("评审")).toBeNull();
    expect(within(dialog).queryByText("数据")).toBeNull();
    expect(within(dialog).queryByText("决策")).toBeNull();
    expect(within(dialog).queryByText("预案")).toBeNull();
  });

  it("shows an honest empty state when the artifacts have no design", async () => {
    apiMock.artifacts.mockResolvedValue({});
    renderViewer();

    const dialog = await screen.findByTestId("disc-design-spec-dialog");
    expect(await within(dialog).findByText(/设计规格尚未生成或未写入快照/)).toBeTruthy();
    expect(within(dialog).queryByText("座位查询")).toBeNull();
    expect(within(dialog).queryByText("模块")).toBeNull();
  });

  it("refreshes an empty snapshot after generation completes", async () => {
    apiMock.artifacts.mockResolvedValueOnce({}).mockResolvedValue(DESIGN_RUN.artifacts);
    renderViewer();

    const dialog = await screen.findByTestId("disc-design-spec-dialog");
    fireEvent.click(await within(dialog).findByRole("button", { name: "刷新快照" }));
    expect(await within(dialog).findByText("座位查询")).toBeTruthy();
    expect(apiMock.artifacts).toHaveBeenCalledTimes(2);
  });

  it("shows an honest empty state without a run id and never fetches", async () => {
    renderViewer({ runId: "" });

    const dialog = await screen.findByTestId("disc-design-spec-dialog");
    expect(within(dialog).getByText(/还没有设计运行/)).toBeTruthy();
    expect(apiMock.run).not.toHaveBeenCalled();
    expect(apiMock.artifacts).not.toHaveBeenCalled();
  });

  it("offers a retry that only refetches api.artifacts", async () => {
    apiMock.artifacts.mockRejectedValueOnce(new Error("快照加载失败")).mockResolvedValue(DESIGN_RUN.artifacts);
    renderViewer();

    const dialog = await screen.findByTestId("disc-design-spec-dialog");
    expect(await within(dialog).findByText("快照加载失败")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "重试" }));

    expect(await within(dialog).findByText("座位查询")).toBeTruthy();
    expect(apiMock.artifacts).toHaveBeenCalledTimes(2);
    expect(apiMock.artifacts).toHaveBeenCalledWith("design-run");
  });

  it("closes through Esc, the mask and the close button like SpecViewer", async () => {
    const props = renderViewer();
    await screen.findByTestId("disc-design-spec-dialog");

    fireEvent.keyDown(document, { key: "Escape" });
    expect(props.onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("disc-design-spec-mask"));
    expect(props.onClose).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(props.onClose).toHaveBeenCalledTimes(3);
  });

  it("renders nothing while closed and does not fetch", () => {
    renderViewer({ open: false });
    expect(screen.queryByTestId("disc-design-spec-dialog")).toBeNull();
    expect(apiMock.run).not.toHaveBeenCalled();
    expect(apiMock.artifacts).not.toHaveBeenCalled();
  });

  // v4 核心回归：真实 GET /runs/:id 不含 artifacts；设计正文必须来自 /runs/:id/artifacts。
  it("shows design from GET /runs/:id/artifacts even when GET /runs/:id has no artifacts", async () => {
    apiMock.run.mockResolvedValue(RUN_VIEW);
    apiMock.artifacts.mockResolvedValue(DESIGN_RUN.artifacts);
    renderViewer();
    const dialog = await screen.findByTestId("disc-design-spec-dialog");
    expect(await within(dialog).findByText("座位查询")).toBeTruthy();
    expect(within(dialog).queryByText(/设计规格尚未生成或未写入快照/)).toBeNull();
    expect(apiMock.artifacts).toHaveBeenCalledWith("design-run");
  });

  it("renders the design body when the run has no design_reviews", async () => {
    apiMock.artifacts.mockResolvedValue({ design: DESIGN_RUN.artifacts.design });
    renderViewer();
    const dialog = await screen.findByTestId("disc-design-spec-dialog");
    expect(await within(dialog).findByText("座位查询")).toBeTruthy();
    expect(within(dialog).getByText("学生端页面")).toBeTruthy();
    expect(within(dialog).queryByText(/设计规格尚未生成或未写入快照/)).toBeNull();
    expect(within(dialog).queryByText("评审")).toBeNull();
  });

  it("polls an empty snapshot only while generation is running", async () => {
    vi.useFakeTimers();
    apiMock.artifacts.mockResolvedValueOnce({}).mockResolvedValue(DESIGN_RUN.artifacts);
    renderViewer({ status: "running" });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByText(/设计规格尚未生成或未写入快照/)).toBeTruthy();
    expect(apiMock.artifacts).toHaveBeenCalledTimes(1);

    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(screen.getByText("座位查询")).toBeTruthy();
    expect(apiMock.artifacts).toHaveBeenCalledTimes(2);
  });

  it("does not auto-poll empty snapshots unless status is running", async () => {
    vi.useFakeTimers();
    apiMock.artifacts.mockResolvedValue({});
    for (const status of ["awaiting_confirmation", "approved", "failed", "blocked", undefined] as const) {
      cleanup();
      renderViewer(status === undefined ? {} : { status });
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      const dialog = screen.getByTestId("disc-design-spec-dialog");
      expect(within(dialog).getByText(/设计规格尚未生成或未写入快照/)).toBeTruthy();
      expect(within(dialog).getByRole("button", { name: "刷新快照" })).toBeTruthy();
      const calls = apiMock.artifacts.mock.calls.length;
      await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
      expect(apiMock.artifacts).toHaveBeenCalledTimes(calls);
    }
  });
});