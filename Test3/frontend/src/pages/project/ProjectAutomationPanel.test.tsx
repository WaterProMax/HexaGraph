import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProjectAutomationPanel } from "./ProjectAutomationPanel";

const startAutomation = vi.hoisted(() => vi.fn());
const projectLocalRun = vi.hoisted(() => vi.fn());
vi.mock("../../api/client", () => ({ api: { startAutomation, projectLocalRun } }));

const run = {
  id: "run-1", revision: 3, plan_hash: "a".repeat(64), status: "running",
  gates: [{ id: "plan-gate", kind: "PLAN基线确认", status: "pending" }],
};

describe("ProjectAutomationPanel", () => {
  afterEach(cleanup);
  beforeEach(() => { startAutomation.mockReset(); projectLocalRun.mockReset(); });

  it("offers recovery without budget inputs for a task above its former cap", async () => {
    const stopped = { ...run, automation: { status: "blocked" },
      gates: [{ ...run.gates[0], status: "approved" }],
      execution_budget: { used: 25_000_000, limit: 0 },
      task_budget_usage: [{ task_code: "T1", used: 5_000_000, base_limit: 0, effective_limit: 0, state: "needs_human" }] };
    render(<ProjectAutomationPanel run={stopped} onChange={() => {}} />);
    expect((screen.getByRole("button", {name: "查看模型消耗"}) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByText(/T1 任务额度不足/)).toBeNull();
    fireEvent.click(screen.getByRole("button", {name: "恢复执行"}));
    expect(await screen.findByText(/运行总额度未设上限/)).toBeTruthy();
    expect(screen.queryByLabelText("T1 额外任务预算")).toBeNull();
  });

  it("offers native preview for a repaired mini-program without relaunching a stale web service", async () => {
    projectLocalRun.mockResolvedValue({ status:"stopped", services:[],
      delivery:{kind:"wechat", root:"D:/ledger", pages:["pages/main"], issues:[]} });
    const finished = { ...run, project_id:"p", status:"done",
      automation:{ status:"blocked", phase:"starting_application", error:"frontend 缺少 index.html" } };
    render(<ProjectAutomationPanel run={finished} onChange={() => {}} />);
    expect(await screen.findByText("D:/ledger")).toBeTruthy();
    expect(screen.queryByText(/缺少 index.html/)).toBeNull();
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it("resumes final acceptance without a stale PLAN success or interrupted-task prompt", async () => {
    startAutomation.mockResolvedValue({ automation: { status: "preparing" } });
    const stopped = { ...run, stage: "8", recovery_pending: true,
      automation: { status: "blocked", error: "自动执行失败", phase: "accepting", error_type: "ValueError" },
      gates: [{ ...run.gates[0], status: "approved", payload: { candidate_id: "adopted" } }] };
    render(<ProjectAutomationPanel run={stopped} tasks={[{ code: "T1", state: "done" }]} onChange={() => {}} />);
    expect(screen.queryByText(/修订计划已批准/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "继续最终验收" }));
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(startAutomation).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: "确认并验收" }));
    expect(startAutomation).toHaveBeenCalledWith(run.id, expect.objectContaining({
      resume_failed_tasks: true, reconcile_obsolete_attempts: false, additional_task_tokens: {},
    }));
  });

  it("shows a server receipt immediately and durable live progress after refresh without a second start", async () => {
    startAutomation.mockResolvedValue({ automation: { status: "preparing", approved_at: 123 } });
    const stopped = { ...run, recovery_pending: true, automation: { status: "blocked", plan_hash: run.plan_hash, approved_at: 100 },
      gates: [{ ...run.gates[0], status: "approved" }] };
    const { rerender } = render(<ProjectAutomationPanel run={stopped} onChange={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "恢复执行" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "确认核实中断任务" }));
    fireEvent.click(await screen.findByRole("button", { name: "确认并恢复" }));
    expect((await screen.findByTestId("automation-start-receipt")).textContent).toContain("恢复请求已接收，正在刷新执行状态");
    const active = { ...stopped, automation: { status: "executing", plan_hash: run.plan_hash, approved_at: 123 } };
    rerender(<ProjectAutomationPanel run={active} tasks={[{ code: "OTHER", state: "running" }]} onChange={() => {}} />);
    expect(screen.getByTestId("automation-start-receipt").textContent).toContain("恢复确认已生效");
    expect(screen.getByTestId("automation-start-receipt").textContent).toContain("OTHER");
    expect(startAutomation).toHaveBeenCalledOnce();
    rerender(<ProjectAutomationPanel key="refreshed" run={active} tasks={[{ code: "OTHER", state: "verifying" }]} onChange={() => {}} />);
    expect(screen.getByTestId("automation-start-receipt").textContent).toContain("恢复确认已生效");
    expect(startAutomation).toHaveBeenCalledOnce();
  });

  it("explains a deferred confirmation and opens a fresh human confirmation after the active session ends", async () => {
    const request = { runId: run.id, nonce: 1, planHash: run.plan_hash };
    const active = { ...run, automation: { status: "executing", plan_hash: "previous-plan" }, gates: [{ ...run.gates[0], status: "approved" }] };
    const { rerender } = render(<ProjectAutomationPanel run={active} tasks={[{ code: "T-live", state: "running" }]} confirmationRequest={request} onChange={() => {}} />);
    expect(screen.getByTestId("automation-revision-wait").textContent).toContain("T-live");
    expect(screen.getByTestId("automation-revision-wait").textContent).toContain("会话结束后将打开新计划的确认窗口");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(startAutomation).not.toHaveBeenCalled();
    rerender(<ProjectAutomationPanel run={{ ...active, automation: { status: "waiting_decision" } }} confirmationRequest={request} onChange={() => {}} />);
    expect(await screen.findByRole("dialog", { name: "确认恢复执行" })).toBeTruthy();
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it("consumes a successful confirmation so execution never shows the old waiting notice or reopens it later", async () => {
    startAutomation.mockResolvedValue({ automation: { status: "preparing", approved_at: 200 } });
    const request = { runId: run.id, nonce: 1, planHash: run.plan_hash };
    const stopped = { ...run, recovery_pending: true, automation: { status: "waiting_decision", approved_at: 100 },
      gates: [{ ...run.gates[0], status: "approved" }] };
    const handled = vi.fn();
    const { rerender } = render(<ProjectAutomationPanel run={stopped} confirmationRequest={request} onConfirmationHandled={handled} onChange={() => {}} />);
    expect(await screen.findByRole("dialog", { name: "确认恢复执行" })).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { name: "确认核实中断任务" }));
    fireEvent.click(screen.getByRole("button", { name: "确认并恢复" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(handled).toHaveBeenCalledWith(request);
    const active = { ...stopped, automation: { status: "executing", plan_hash: run.plan_hash, approved_at: 200 } };
    rerender(<ProjectAutomationPanel run={active} tasks={[{ code: "W3-02", state: "running" }, { code: "W7-06", state: "verifying" }]}
      confirmationRequest={request} onChange={() => {}} />);
    expect(screen.queryByTestId("automation-revision-wait")).toBeNull();
    expect(screen.getByTestId("automation-start-receipt").textContent).toContain("正在执行或验收：W3-02、W7-06");
    expect(screen.getByTestId("automation-start-receipt").textContent).toContain("系统将按计划继续推进");
    expect(screen.getByTestId("automation-start-receipt").textContent).not.toContain("受阻");
    expect(screen.queryByRole("dialog")).toBeNull();
    rerender(<ProjectAutomationPanel run={{ ...active, automation: { ...active.automation, status: "waiting_decision" } }}
      confirmationRequest={request} onChange={() => {}} />);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(startAutomation).toHaveBeenCalledOnce();
  });

  it("ignores a stale confirmation intent when the current plan is already executing", () => {
    render(<ProjectAutomationPanel run={{ ...run, recovery_pending: true,
      automation: { status: "executing", plan_hash: run.plan_hash } }} tasks={[{ code: "T01", state: "running" }]}
      confirmationRequest={{ runId: run.id, nonce: 1, planHash: run.plan_hash }} onChange={() => {}} />);
    expect(screen.queryByTestId("automation-revision-wait")).toBeNull();
    expect(screen.getByTestId("automation-start-receipt").textContent).toContain("系统将按计划继续推进");
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it("does not resurrect a cancelled confirmation after execution state changes", async () => {
    const request = { runId: run.id, nonce: 1, planHash: run.plan_hash };
    const stopped = { ...run, automation: { status: "waiting_decision" }, gates: [{ ...run.gates[0], status: "approved" }] };
    const { rerender } = render(<ProjectAutomationPanel run={stopped} confirmationRequest={request} onChange={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "取消" }));
    rerender(<ProjectAutomationPanel run={{ ...stopped, automation: { status: "executing", plan_hash: "previous-plan" } }} confirmationRequest={request} onChange={() => {}} />);
    rerender(<ProjectAutomationPanel run={stopped} confirmationRequest={request} onChange={() => {}} />);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByTestId("automation-revision-wait")).toBeNull();
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it("cancels a deferred confirmation if its reviewed plan changes", async () => {
    const request = { runId: run.id, nonce: 1, planHash: run.plan_hash };
    const active = { ...run, automation: { status: "executing" } };
    const { rerender } = render(<ProjectAutomationPanel run={active} confirmationRequest={request} onChange={() => {}} />);
    rerender(<ProjectAutomationPanel run={{ ...active, plan_hash: "new-plan", automation: { status: "waiting_decision" } }} confirmationRequest={request} onChange={() => {}} />);
    expect(await screen.findByText("等待期间计划已改变，请重新审查差异后确认恢复。")).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it("distinguishes current execution from a new local revision and never claims that revision is queued", () => {
    const current = { ...run, recovery_pending: true, automation: { status: "executing", plan_hash: run.plan_hash },
      gates: [...run.gates, { id: "G-new", status: "pending", kind: "重排提案", payload: { task: "W3-02", local_revision_required: true } }] };
    const { rerender } = render(<ProjectAutomationPanel run={current} tasks={[{ code: "W7-06", state: "running" }]} onChange={() => {}} />);
    expect(screen.getByTestId("automation-revision-wait").textContent).toContain("待处理局部修订：W3-02");
    expect(screen.getByTestId("automation-revision-wait").textContent).not.toContain("已排队");
    expect(screen.getByTestId("automation-start-receipt").textContent).toContain("恢复确认已生效");
    rerender(<ProjectAutomationPanel run={{ ...current, automation: { status: "waiting_decision" } }} onChange={() => {}} />);
    expect(screen.getByTestId("automation-revision-wait").textContent).toContain("请先完成待处理的局部修订及审批");
    expect(screen.queryByRole("button", { name: "恢复执行" })).toBeNull();
    expect(startAutomation).not.toHaveBeenCalled();
  });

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
      resume_failed_tasks: false, additional_task_tokens: {},
      reconcile_obsolete_attempts: false,
    }));
    await waitFor(() => expect(changed).toHaveBeenCalledOnce());
  });

  it("requires recovery acknowledgement after the latest controller error fields have been cleared", async () => {
    startAutomation.mockResolvedValue({});
    render(<ProjectAutomationPanel run={{ ...run, automation: { status: "waiting_decision" }, recovery_pending: true,
      recoverable_tasks: ["T01"], reconciliation_tasks: [], gates: [{ ...run.gates[0], status: "approved" }] }} onChange={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "恢复执行" }));
    const submit = await screen.findByRole("button", { name: "确认并恢复" });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    expect(startAutomation).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox", { name: "确认核实中断任务" }));
    fireEvent.click(submit);
    await waitFor(() => expect(startAutomation).toHaveBeenCalledWith(run.id, expect.objectContaining({
      resume_failed_tasks: true, reconcile_obsolete_attempts: true,
    })));
  });

  it("shows a server rejection and does not report success", async () => {
    startAutomation.mockRejectedValue(new Error("计划已改变"));
    const changed = vi.fn();
    render(<ProjectAutomationPanel run={run} onChange={changed} />);
    fireEvent.click(screen.getByRole("button", { name: "批准并自动执行" }));
    fireEvent.click(await screen.findByRole("button", { name: "批准并开始" }));
    expect(await screen.findByText("计划已改变")).toBeTruthy();
    expect(screen.queryByTestId("automation-start-receipt")).toBeNull();
    expect(changed).not.toHaveBeenCalled();
  });

  it("binds recovery and explicitly entered credit to the newly approved plan", async () => {
    startAutomation.mockResolvedValue({});
    render(<ProjectAutomationPanel run={{ ...run,
      automation: { status: "waiting_decision" }, recoverable_tasks: ["T09"],
      reconciliation_tasks: ["T09"],
      gates: [{ ...run.gates[0], status: "approved", payload: { candidate_id: "new-plan" } }],
      task_budget_usage: [{ task_code: "T09", used: 2100000, base_limit: 1500000 }],
    }} onChange={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "恢复执行" }));
    const credit = screen.getByRole("spinbutton", { name: "T09 额外任务预算" });
    expect((credit as HTMLInputElement).value).toBe("0");
    const oldAttempt = screen.getByRole("checkbox");
    expect((oldAttempt as HTMLInputElement).checked).toBe(false);
    fireEvent.click(oldAttempt);
    fireEvent.change(credit, { target: { value: "1500000" } });
    fireEvent.click(screen.getByRole("button", { name: "确认并恢复" }));
    await waitFor(() => expect(startAutomation).toHaveBeenCalledWith("run-1", expect.objectContaining({
      resume_failed_tasks: true, additional_task_tokens: { T09: 1500000 }, plan_hash: run.plan_hash,
      reconcile_obsolete_attempts: true,
    })));
  });

  it("does not offer another start while executing", () => {
    render(<ProjectAutomationPanel run={{ ...run, automation: { status: "executing" } }} onChange={() => {}} />);
    expect(screen.getByText("Bot 正在执行任务")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "批准并自动执行" })).toBeNull();
  });

  it("offers a direct task approval entry with the affected task already selected", async () => {
    render(<ProjectAutomationPanel run={{ ...run, automation: { status: "waiting_decision" },
      execution_budget: { used: 10_000_000, limit: 20_000_000 },
      task_budget_usage: [{ task_code: "W3-02", title: "面板样式", state: "needs_human", used: 3_867_231, base_limit: 1_500_000 }],
    }} onChange={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "批准 W3-02 额外任务额度" }));
    expect(await screen.findByRole("dialog", { name: "额度管理与追加审批" })).toBeTruthy();
    expect((screen.getByRole("spinbutton", { name: "W3-02 追加额度" }) as HTMLInputElement).value).toBe("0");
    expect(screen.getByText(/至少追加 2,367,232/)).toBeTruthy();
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it("prevents recovery with insufficient task credit and links directly to separate approval", async () => {
    render(<ProjectAutomationPanel run={{ ...run, automation: { status: "waiting_decision" },
      execution_budget: { used: 10_000_000, limit: 20_000_000 },
      task_budget_usage: [{ task_code: "W3-02", state: "needs_human", used: 3_867_231, base_limit: 1_500_000 }],
    }} onChange={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "恢复执行" }));
    expect((screen.getByRole("button", { name: "确认并恢复" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "先批准任务额度" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "确认恢复执行" })).toBeNull());
    expect(await screen.findByRole("dialog", { name: "额度管理与追加审批" })).toBeTruthy();
    expect(screen.getByRole("spinbutton", { name: "W3-02 追加额度" })).toBeTruthy();
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it("requires confirming an environment or budget interruption before recovery", () => {
    render(<ProjectAutomationPanel run={{ ...run, automation: { status: "interrupted", error_type: "LocalRunError" },
      gates: [{ ...run.gates[0], status: "approved" }], recoverable_tasks: ["T01"],
    }} onChange={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "恢复执行" }));
    const submit = screen.getByRole("button", { name: "确认并恢复" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: "确认核实中断任务" }));
    expect(submit.disabled).toBe(false);
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it("always exposes budget management when total budget is exhausted, including paused runs", async () => {
    render(<ProjectAutomationPanel run={{ ...run, automation: { status: "paused" },
      execution_budget: { used: 20_250_105, limit: 20_000_000 }, task_budget_usage: [],
    }} onChange={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "额度管理 / 追加额度" }));
    expect(await screen.findByRole("dialog", { name: "额度管理与追加审批" })).toBeTruthy();
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it("opens the requested recovery confirmation without submitting and makes the full acknowledgement clickable", async () => {
    render(<ProjectAutomationPanel run={{ ...run, automation: { status: "waiting_decision" },
      gates: [{ ...run.gates[0], status: "approved", payload: { candidate_id: "approved-local" } }],
      reconciliation_tasks: ["T01"], recoverable_tasks: ["T01"],
    }} onChange={() => {}} confirmationRequest={{ runId: "run-1", nonce: 1 }} />);
    expect(await screen.findByRole("dialog", { name: "确认恢复执行" })).toBeTruthy();
    const submit = screen.getByRole("button", { name: "确认并恢复" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(startAutomation).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("确认核实中断任务（必选）"));
    expect((screen.getByRole("checkbox", { name: "确认核实中断任务" }) as HTMLInputElement).checked).toBe(true);
    expect(submit.disabled).toBe(false);
    expect(screen.getByText("已确认，可以点击“确认并恢复”。")).toBeTruthy();
    expect(startAutomation).not.toHaveBeenCalled();
  });

  it.each([false, true])("lets the owner confirm a timeout without repeating granted credit (pending attempts: %s)", async (pendingAttempts) => {
    startAutomation.mockResolvedValue({});
    render(<ProjectAutomationPanel run={{ ...run,
      automation: { status: "blocked", error_type: "TimeoutError", error: "自动执行超过时限，已停止" },
      gates: [{ ...run.gates[0], status: "approved" }],
      reconciliation_tasks: pendingAttempts ? ["T01", "T02"] : [], recovery_pending: true,
      execution_budget: { used: 8517820, limit: 20000000 },
      task_budget_usage: [{ task_code: "W8-09", used: 2113339, base_limit: 1500000, approved_extra: 1500000, effective_limit: 3000000 }],
    }} onChange={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "恢复执行" }));
    const resume = screen.getByRole("button", { name: "确认并恢复" }) as HTMLButtonElement;
    expect(resume.disabled).toBe(true);
    expect(startAutomation).not.toHaveBeenCalled();
    expect(screen.getByText(/当前任务额度 3,000,000/)).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { name: "确认核实中断任务" }));
    expect(resume.disabled).toBe(false);
    fireEvent.click(resume);
    await waitFor(() => expect(startAutomation).toHaveBeenCalledWith("run-1", expect.objectContaining({
      resume_failed_tasks: true, reconcile_obsolete_attempts: true, additional_task_tokens: {},
      expected_revision: 3, plan_hash: run.plan_hash,
    })));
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
});
