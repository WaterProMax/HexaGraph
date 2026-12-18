import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  fireEvent.change(screen.getByRole("textbox", { name: "增加总预算理由" }), { target: { value: "核对剩余任务后批准额度" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "确认增加总预算" }));
};
const submit = () => screen.getByRole("button", { name: "确认增加总预算（不启动）" }) as HTMLButtonElement;
describe("RunBudgetDialog", () => {
  afterEach(cleanup);
  beforeEach(() => approveBudget.mockReset());
  it("requires positive sufficient credit and acknowledgement, but permits an empty note", () => {
    render(<RunBudgetDialog run={run} onClose={() => {}} onChange={() => {}} />);
    expect(submit().disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: "确认增加总预算" }));
    expect(submit().disabled).toBe(true);
    fireEvent.change(screen.getByRole("spinbutton", { name: "增加项目总预算" }), { target: { value: "100000" } });
    expect(submit().disabled).toBe(true);
    fireEvent.change(screen.getByRole("spinbutton", { name: "增加项目总预算" }), { target: { value: "5000000" } });
    expect(submit().disabled).toBe(false);
    expect(approveBudget).not.toHaveBeenCalled();
  });
  it("approves the displayed cap without starting and shows persistent server success", async () => {
    approveBudget.mockResolvedValue({ approval: { after: 25_000_000, tasks: [] } });
    const changed = vi.fn();
    render(<RunBudgetDialog run={run} onClose={() => {}} onChange={changed} />);
    fireEvent.change(screen.getByRole("spinbutton", { name: "增加项目总预算" }), { target: { value: "5000000" } });
    fillReasonAndAck(); fireEvent.click(submit());
    await waitFor(() => expect(approveBudget).toHaveBeenCalledWith("run-1", expect.objectContaining({
      expected_revision: 7, expected_run_limit: 20_000_000, plan_hash: run.plan_hash,
      additional_run_tokens: 5_000_000, additional_task_tokens: {}, confirm_budget_increase: true,
    })));
    expect(await screen.findByText("项目总预算已增加，执行仍保持停止")).toBeTruthy();
    expect(changed).toHaveBeenCalledOnce();
    expect(screen.queryByRole("button", { name: "确认增加总预算（不启动）" })).toBeNull();
  });
  it("shows task spend as read-only and never sends a per-task amount", () => {
    render(<RunBudgetDialog run={{ ...run, execution_budget: { used: 1_000_000, limit: 20_000_000 } }}
      initialTaskCodes={["T01"]} onClose={() => {}} onChange={() => {}} />);
    expect(screen.queryByRole("spinbutton", { name: /追加额度|额外任务/ })).toBeNull();
    expect(screen.getByText(/T01 记录测试/)).toBeTruthy();
    expect(screen.getByText("3,100,000")).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(approveBudget).not.toHaveBeenCalled();
  });
  it("preserves the request ID on a retry even if the parent refreshes after a lost response", async () => {
    approveBudget.mockRejectedValueOnce(new Error("响应中断，请重试"))
      .mockResolvedValueOnce({ approval: { after: 25_000_000, tasks: [] } });
    const props = { onClose: () => {}, onChange: () => {} };
    const { rerender } = render(<RunBudgetDialog run={run} {...props} />);
    fireEvent.change(screen.getByRole("spinbutton", { name: "增加项目总预算" }), { target: { value: "5000000" } });
    fillReasonAndAck(); fireEvent.click(submit());
    expect(await screen.findByText("响应中断，请重试")).toBeTruthy();
    rerender(<RunBudgetDialog run={{ ...run, revision: 8, execution_budget: { used: 20_250_105, limit: 25_000_000 } }} {...props} />);
    fireEvent.click(submit());
    await waitFor(() => expect(approveBudget).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("项目总预算已增加，执行仍保持停止")).toBeTruthy();
    expect(approveBudget.mock.calls[1][1]).toEqual(approveBudget.mock.calls[0][1]);
  });
  it("blocks saving while the driver remains paused and permits cancel without writes", () => {
    const close = vi.fn();
    render(<RunBudgetDialog run={{ ...run, automation: { status: "paused" } }} onClose={close} onChange={() => {}} />);
    fireEvent.change(screen.getByRole("spinbutton", { name: "增加项目总预算" }), { target: { value: "5000000" } });
    fillReasonAndAck(); expect(submit().disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(close).toHaveBeenCalledOnce(); expect(approveBudget).not.toHaveBeenCalled();
  });
});
