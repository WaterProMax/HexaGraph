import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RunBudgetDialog } from "./RunBudgetDialog";

const approveBudget = vi.hoisted(() => vi.fn());
vi.mock("../../api/client", () => ({ api: { approveBudget } }));
const run = { id: "run-1", revision: 7, plan_hash: "a".repeat(64), status: "waiting", automation: { status: "blocked" },
  execution_budget: { used: 20_250_105, limit: 20_000_000 },
  task_budget_usage: [
    { task_code: "T01", title: "记录测试", state: "needs_human", used: 3_100_000, base_limit: 3_000_000, effective_limit: 3_000_000 },
    { task_code: "T02", title: "已完成任务", state: "done", used: 100_000, base_limit: 1_500_000 },
    { task_code: "T03", title: "未开始任务", state: "pending", used: 0, base_limit: 1_500_000 },
  ], budget_approvals: [],
};
const fillReasonAndAck = () => {
  fireEvent.change(screen.getByRole("textbox", { name: "追加额度理由" }), { target: { value: "核对剩余任务后批准额度" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "确认追加额度" }));
};
const submit = () => screen.getByRole("button", { name: "确认追加额度（不启动）" }) as HTMLButtonElement;
describe("RunBudgetDialog", () => {
  afterEach(cleanup);
  beforeEach(() => approveBudget.mockReset());
  it("requires positive sufficient credit and acknowledgement, but permits an empty note", () => {
    render(<RunBudgetDialog run={run} onClose={() => {}} onChange={() => {}} />);
    expect(submit().disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: "确认追加额度" }));
    expect(submit().disabled).toBe(true);
    fireEvent.change(screen.getByRole("spinbutton", { name: "追加运行总额度" }), { target: { value: "100000" } });
    expect(submit().disabled).toBe(true);
    fireEvent.change(screen.getByRole("spinbutton", { name: "追加运行总额度" }), { target: { value: "5000000" } });
    expect(submit().disabled).toBe(false);
    expect(approveBudget).not.toHaveBeenCalled();
  });
  it("approves the displayed cap without starting and shows persistent server success", async () => {
    approveBudget.mockResolvedValue({ approval: { after: 25_000_000, tasks: [] } });
    const changed = vi.fn();
    render(<RunBudgetDialog run={run} onClose={() => {}} onChange={changed} />);
    fireEvent.change(screen.getByRole("spinbutton", { name: "追加运行总额度" }), { target: { value: "5000000" } });
    fillReasonAndAck(); fireEvent.click(submit());
    await waitFor(() => expect(approveBudget).toHaveBeenCalledWith("run-1", expect.objectContaining({
      expected_revision: 7, expected_run_limit: 20_000_000, plan_hash: run.plan_hash,
      additional_run_tokens: 5_000_000, additional_task_tokens: {}, confirm_budget_increase: true,
    })));
    expect(await screen.findByText("追加额度已生效，执行仍保持停止")).toBeTruthy();
    expect(changed).toHaveBeenCalledOnce();
    expect(screen.queryByRole("button", { name: "确认追加额度（不启动）" })).toBeNull();
  });
  it("lets the owner choose a task before it hits its budget", async () => {
    approveBudget.mockResolvedValue({ approval: { after: 20_000_000, tasks: [{ task_code: "T03" }] } });
    render(<RunBudgetDialog run={{ ...run, execution_budget: { used: 1_000_000, limit: 20_000_000 } }} onClose={() => {}} onChange={() => {}} />);
    const chooser = screen.getByRole("combobox", { name: "选择追加额度的任务" }) as HTMLInputElement;
    fireEvent.mouseDown(chooser);
    expect(chooser.readOnly).toBe(false);
    const options = await screen.findAllByText("T03 未开始任务", { exact: true });
    fireEvent.click(options.find(item => item.classList.contains("ant-select-item-option-content"))!);
    fireEvent.change(screen.getByRole("spinbutton", { name: "T03 追加额度" }), { target: { value: "500000" } });
    fillReasonAndAck(); fireEvent.click(submit());
    await waitFor(() => expect(approveBudget).toHaveBeenCalledWith("run-1", expect.objectContaining({ additional_run_tokens: 0, additional_task_tokens: { T03: 500_000 } })));
  });

  it("approves only the preselected task after explicit credit and acknowledgement", async () => {
    approveBudget.mockResolvedValue({ approval: { after: 20_000_000, tasks: [{ task_code: "T01" }] } });
    render(<RunBudgetDialog run={{ ...run, execution_budget: { used: 1_000_000, limit: 20_000_000 } }}
      initialTaskCodes={["T01", "T02"]} onClose={() => {}} onChange={() => {}} />);
    expect(screen.queryByRole("spinbutton", { name: "T02 追加额度" })).toBeNull();
    fireEvent.change(screen.getByRole("spinbutton", { name: "T01 追加额度" }), { target: { value: "1500000" } });
    expect(submit().disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: "确认追加额度" }));
    fireEvent.click(submit());
    await waitFor(() => expect(approveBudget).toHaveBeenCalledWith("run-1", expect.objectContaining({
      additional_run_tokens: 0, additional_task_tokens: { T01: 1_500_000 }, reason: "", confirm_budget_increase: true,
    })));
  });

  it("names the hidden insufficient task and exact shortfall next to the disabled submit button", () => {
    render(<RunBudgetDialog run={{ ...run, execution_budget: { used: 35_502_121, limit: 53_000_000 }, task_budget_usage: [
      { task_code: "W3-02", state: "needs_human", used: 3_867_231, base_limit: 1_500_000 },
      { task_code: "W7-06", state: "needs_human", used: 2_333_504, base_limit: 1_500_000 },
    ] }} initialTaskCodes={["W3-02", "W7-06"]} onClose={() => {}} onChange={() => {}} />);
    fireEvent.change(screen.getByRole("spinbutton", { name: "追加运行总额度" }), { target: { value: "20000000" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: "W3-02 追加额度" }), { target: { value: "1500000" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: "W7-06 追加额度" }), { target: { value: "1000000" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "确认追加额度" }));
    const blockers = screen.getByTestId("budget-submit-blockers");
    expect(blockers.textContent).toContain("W3-02");
    expect(blockers.textContent).toContain("还需增加 867,232");
    expect(blockers.textContent).not.toContain("W7-06");
    expect(submit().disabled).toBe(true);
    fireEvent.click(within(blockers).getByRole("button", { name: "修改 W3-02" }));
    expect(document.activeElement).toBe(screen.getByRole("spinbutton", { name: "W3-02 追加额度" }));
    fireEvent.change(screen.getByRole("spinbutton", { name: "W3-02 追加额度" }), { target: { value: "3000000" } });
    expect(submit().disabled).toBe(false);
    expect(screen.queryByTestId("budget-submit-blockers")).toBeNull();
    expect(approveBudget).not.toHaveBeenCalled();
  });
  it("preserves the request ID on a retry even if the parent refreshes after a lost response", async () => {
    approveBudget.mockRejectedValueOnce(new Error("响应中断，请重试"))
      .mockResolvedValueOnce({ approval: { after: 25_000_000, tasks: [] } });
    const props = { onClose: () => {}, onChange: () => {} };
    const { rerender } = render(<RunBudgetDialog run={run} {...props} />);
    fireEvent.change(screen.getByRole("spinbutton", { name: "追加运行总额度" }), { target: { value: "5000000" } });
    fillReasonAndAck(); fireEvent.click(submit());
    expect(await screen.findByText("响应中断，请重试")).toBeTruthy();
    rerender(<RunBudgetDialog run={{ ...run, revision: 8, execution_budget: { used: 20_250_105, limit: 25_000_000 } }} {...props} />);
    fireEvent.click(submit());
    await waitFor(() => expect(approveBudget).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("追加额度已生效，执行仍保持停止")).toBeTruthy();
    expect(approveBudget.mock.calls[1][1]).toEqual(approveBudget.mock.calls[0][1]);
  });
  it("blocks saving while the driver remains paused and permits cancel without writes", () => {
    const close = vi.fn();
    render(<RunBudgetDialog run={{ ...run, automation: { status: "paused" } }} onClose={close} onChange={() => {}} />);
    fireEvent.change(screen.getByRole("spinbutton", { name: "追加运行总额度" }), { target: { value: "5000000" } });
    fillReasonAndAck(); expect(submit().disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(close).toHaveBeenCalledOnce(); expect(approveBudget).not.toHaveBeenCalled();
  });
});
