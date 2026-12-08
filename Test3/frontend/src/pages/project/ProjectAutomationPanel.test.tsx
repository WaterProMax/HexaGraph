import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProjectAutomationPanel } from "./ProjectAutomationPanel";

const startAutomation = vi.hoisted(() => vi.fn());
const projectLocalRun = vi.hoisted(() => vi.fn());
const iterateRun = vi.hoisted(() => vi.fn());
const runStatus = vi.hoisted(() => vi.fn());
vi.mock("../../api/client", () => ({ api: { startAutomation, projectLocalRun, iterateRun, run: runStatus } }));

const run = {
  id: "run-1", revision: 3, plan_hash: "a".repeat(64), status: "running",
  gates: [{ id: "plan-gate", kind: "PLAN基线确认", status: "pending" }],
};

describe("ProjectAutomationPanel", () => {
  afterEach(cleanup);
  beforeEach(() => { startAutomation.mockReset(); projectLocalRun.mockReset(); iterateRun.mockReset(); runStatus.mockReset(); });

  it("requires explicit confirmation and binds approval to the displayed plan", async () => {
    startAutomation.mockResolvedValue({});
    const changed = vi.fn();
    render(<ProjectAutomationPanel run={run} onChange={changed} />);
    fireEvent.click(screen.getByRole("button", { name: "批准并自动执行" }));
    expect(startAutomation).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: "批准并开始" }));
    await waitFor(() => expect(startAutomation).toHaveBeenCalledWith("run-1", {
      gate_id: "plan-gate", plan_hash: "a".repeat(64), expected_revision: 3,
      confirm_local_execution: true,
    }));
    await waitFor(() => expect(changed).toHaveBeenCalledOnce());
  });

  it("shows a server rejection and does not report success", async () => {
    startAutomation.mockRejectedValue(new Error("计划已改变"));
    const changed = vi.fn();
    render(<ProjectAutomationPanel run={run} onChange={changed} />);
    fireEvent.click(screen.getByRole("button", { name: "批准并自动执行" }));
    fireEvent.click(await screen.findByRole("button", { name: "批准并开始" }));
    expect(await screen.findByText("计划已改变")).toBeTruthy();
    expect(changed).not.toHaveBeenCalled();
  });

  it("does not offer another start while executing", () => {
    render(<ProjectAutomationPanel run={{ ...run, automation: { status: "executing" } }} onChange={() => {}} />);
    expect(screen.getByText("团队正在编写并自测功能 · 自动处理内部评审与重排")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "批准并自动执行" })).toBeNull();
  });

  it("only exposes healthy loopback application links", () => {
    render(<ProjectAutomationPanel run={{ ...run, status: "done", automation: {
      status: "completed", services: [
        { name: "web", status: "running", url: "http://127.0.0.1:12345" },
        { name: "bad", status: "running", url: "https://untrusted.example" },
        { name: "failed", status: "failed", url: "http://127.0.0.1:23456" },
      ],
    } }} onChange={() => {}} />);
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(screen.getByRole("link").getAttribute("href")).toBe("http://127.0.0.1:12345");
    expect(screen.queryByRole("button", { name: "重新确认并自动执行" })).toBeNull();
  });

  it("does not expose a recorded address when the application is no longer running", async () => {
    projectLocalRun.mockResolvedValue({ status: "stopped", services: [] });
    render(<ProjectAutomationPanel run={{ ...run, project_id: "project-1", status: "done", automation: {
      status: "completed", services: [{ name: "web", status: "running", url: "http://127.0.0.1:12345" }],
    } }} onChange={() => {}} />);
    await waitFor(() => expect(projectLocalRun).toHaveBeenCalledWith("project-1"));
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("shows a currently healthy application after refreshing runtime status", async () => {
    projectLocalRun.mockResolvedValue({ status: "running", services: [
      { name: "web", status: "running", url: "http://127.0.0.1:34567" },
    ] });
    render(<ProjectAutomationPanel run={{ ...run, project_id: "project-1", status: "done", automation: {
      status: "completed", services: [],
    } }} onChange={() => {}} />);
    expect((await screen.findByRole("link")).getAttribute("href")).toBe("http://127.0.0.1:34567");
  });

  it("shows a completion note for verified projects without a web preview entry", () => {
    render(<ProjectAutomationPanel run={{ ...run, status: "done", automation: {
      status: "completed", services: [], note: "验收已通过；项目无浏览器预览入口",
    } }} onChange={() => {}} />);
    expect(screen.getByText("验收已通过；项目无浏览器预览入口")).toBeTruthy();
  });

  it("shows the product checklist and submits a plain-language change", async () => {
    iterateRun.mockResolvedValue({ task_codes: ["ITR-01"] });
    runStatus.mockResolvedValue({ automation: { status: "completed" } });
    const changed = vi.fn();
    render(<ProjectAutomationPanel run={{
      ...run,
      status: "done",
      product_summary: "首页已经可以打开。",
      feature_checks: [{ code: "F1", title: "首页", status: "ready", user_note: "可以直接试用。" }],
      engineering_notes: { review_notes: ["断言还可以再细一点"], replans: [{ code: "T01", action: "expand_write_set" }] },
      automation: { status: "completed", services: [{ name: "web", status: "running", url: "http://127.0.0.1:12345" }] },
    }} onChange={changed} />);
    expect(screen.getByTestId("product-summary").textContent).toContain("首页已经可以打开");
    expect(screen.getByTestId("feature-checks").textContent).toContain("可以试用");
    expect(screen.getByRole("link").textContent).toContain("打开预览应用");
    const details = screen.getByText("查看研发详情（可选）").closest("details");
    expect(details?.textContent).toContain("断言还可以再细一点");
    fireEvent.change(screen.getByLabelText("试用一下，还有哪里想改？"), { target: { value: "希望首页有一句欢迎" } });
    fireEvent.click(screen.getByRole("button", { name: "让团队按意见修改" }));
    await waitFor(() => expect(iterateRun).toHaveBeenCalledWith("run-1", {
      feedback: "希望首页有一句欢迎",
      confirm_local_execution: true,
    }));
  });
});
