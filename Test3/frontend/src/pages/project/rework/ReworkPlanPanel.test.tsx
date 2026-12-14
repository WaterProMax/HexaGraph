import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ReworkPreviewResponse } from "../../../api/types";
import { ReworkPlanActions, ReworkPlanPanel } from "./ReworkPlanPanel";

afterEach(cleanup);
const preview = {
  plan_changes: [{ task_code: "T1", title: "业务实现", before: ["TEST"], after: ["CORE"],
    added: ["CORE"], removed: ["TEST"], reason: "联调消费业务产物" }], candidate: null,
} as unknown as ReworkPreviewResponse;

it("explains the running batch, blocks duplicate recovery and enables confirmation after it finishes", () => {
  const next = vi.fn();
  const adopted = { ...preview, candidate: { candidate_id: "C", status: "adopted", run_revision: 1 } } as ReworkPreviewResponse;
  const { rerender } = render(<ReworkPlanPanel preview={adopted} busy={false} onApprove={vi.fn()} onContinue={next}
    run={{ automation: { status: "executing" } }} tasks={[{ code: "OTHER-1", state: "running" }, { code: "OTHER-2", state: "verifying" }, { code: "T1", state: "needs_human" }]} />);
  expect(screen.getByTestId("rework-execution-progress").textContent).toContain("OTHER-1、OTHER-2");
  expect(screen.getByTestId("rework-execution-progress").textContent).toContain("尚未提交新的恢复请求");
  const wait = screen.getByRole("button", { name: "等待当前执行结束" }) as HTMLButtonElement;
  expect(wait.disabled).toBe(true);
  fireEvent.click(wait);
  expect(next).not.toHaveBeenCalled();
  rerender(<ReworkPlanPanel preview={adopted} busy={false} onApprove={vi.fn()} onContinue={next}
    run={{ automation: { status: "waiting_decision" } }} tasks={[{ code: "OTHER-1", state: "done" }, { code: "OTHER-2", state: "done" }, { code: "T1", state: "needs_human" }]} />);
  expect(screen.getByTestId("rework-execution-progress").textContent).toContain("尚未恢复修订任务");
  fireEvent.click(screen.getByRole("button", { name: "下一步：确认恢复执行" }));
  expect(next).toHaveBeenCalledOnce();
});

it.each(["running", "done"])("shows actual revised task progress %s instead of offering recovery again", (state) => {
  const next = vi.fn();
  render(<ReworkPlanPanel preview={{ ...preview, candidate: { candidate_id: "C", status: "adopted", run_revision: 1 } } as ReworkPreviewResponse}
    busy={false} onApprove={vi.fn()} onContinue={next} run={{ automation: { status: "executing" } }} tasks={[{ code: "T1", state }]} />);
  expect((screen.getByTestId("continue-after-rework-approval") as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByTestId("rework-execution-progress").textContent).toContain(state === "running" ? "修订任务已进入执行或验收" : "修订任务已完成");
  expect(next).not.toHaveBeenCalled();
});

it("keeps recovery unavailable after a batch finishes if another local revision still needs review", () => {
  render(<ReworkPlanPanel preview={{ ...preview, candidate: { candidate_id: "old", status: "adopted", run_revision: 1 } } as ReworkPreviewResponse}
    busy={false} onApprove={vi.fn()} onContinue={vi.fn()} run={{ automation: { status: "waiting_decision" },
      gates: [{ kind: "重排提案", status: "pending", payload: { task: "T1" } }] }} tasks={[{ code: "T1", state: "needs_human" }]} />);
  expect(screen.getByTestId("rework-execution-progress").textContent).toContain("T1 重排提案");
  expect(screen.queryByText("审批成功：新计划已批准并生效")).toBeNull();
  expect(screen.getByText(/上次已批准的修订/)).toBeTruthy();
  expect((screen.getByRole("button", { name: "先处理待确认事项" }) as HTMLButtonElement).disabled).toBe(true);
});

it.each(["pending", "adopted"])("hides historical %s PLAN changes and actions after diagnosis changes to code repair", (status) => {
  const current = { ...preview, plan: { route: "task_repair" }, candidate: {
    candidate_id: "old", status, gate_id: "old-gate", gate_status: "approved", run_revision: 9,
  } } as ReworkPreviewResponse;
  render(<><ReworkPlanPanel preview={current} busy={false} onApprove={vi.fn()} />
    <ReworkPlanActions preview={current} busy={false} onApprove={vi.fn()} onContinue={vi.fn()} /></>);
  expect(screen.queryByTestId("rework-plan-diff")).toBeNull();
  expect(screen.queryByTestId("approve-rework-plan")).toBeNull();
  expect(screen.queryByTestId("continue-after-rework-approval")).toBeNull();
});

it("shows the proposed dependency changes without offering premature adoption", () => {
  render(<ReworkPlanPanel preview={preview} busy={false} onApprove={vi.fn()} />);
  expect(screen.getByText("原依赖：TEST")).toBeTruthy();
  expect(screen.getByText("新依赖：CORE")).toBeTruthy();
  expect(screen.queryByTestId("approve-rework-plan")).toBeNull();
});

it("binds human approval to the frozen gate and displayed run revision", () => {
  const approve = vi.fn();
  const { rerender } = render(<ReworkPlanPanel preview={{ ...preview, candidate: {
    candidate_id: "C1", status: "pending", gate_id: "G1", gate_status: "pending", run_revision: 9,
  } }} busy={false} onApprove={approve} />);
  fireEvent.click(screen.getByTestId("approve-rework-plan"));
  expect(approve).toHaveBeenCalledWith("G1", 9);
  rerender(<ReworkPlanPanel preview={{ ...preview, candidate: {
    candidate_id: "C1", status: "adopted", gate_id: "G1", gate_status: "approved", run_revision: 10,
  } }} busy={false} onApprove={approve} />);
  expect(screen.queryByTestId("approve-rework-plan")).toBeNull();
  expect(screen.getByRole("status").textContent).toContain("审批成功：新计划已批准并生效");
});

it("makes submission visible and prevents a second approval while pending", () => {
  const approve = vi.fn();
  render(<ReworkPlanPanel preview={{ ...preview, candidate: {
    candidate_id: "C1", status: "pending", gate_id: "G1", gate_status: "pending", run_revision: 9,
  } }} busy onApprove={approve} />);
  const button = screen.getByTestId("approve-rework-plan") as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  expect(button.textContent).toContain("正在批准新计划");
  fireEvent.click(button);
  expect(approve).not.toHaveBeenCalled();
});

it("offers the next human confirmation after adoption without auto starting it", () => {
  const next = vi.fn();
  const approve = vi.fn();
  render(<ReworkPlanPanel preview={{ ...preview, candidate: {
    candidate_id: "C1", status: "adopted", gate_id: "G1", gate_status: "approved", run_revision: 10,
  } }} busy={false} onApprove={approve} onContinue={next} />);
  expect(next).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "下一步：确认恢复执行" }));
  expect(next).toHaveBeenCalledOnce();
  expect(approve).not.toHaveBeenCalled();
});

it("shows contract, test scope and executable acceptance before human approval", () => {
  render(<ReworkPlanPanel preview={{ ...preview, plan_changes: [{ ...preview.plan_changes![0], field_changes: [
    { field: "description", before: "ambiguous contract", after: "amount_cents stays in integer cents" },
    { field: "write_set", before: ["src/record.js"], after: ["src/record.js", "tests/record.test.js"] },
    { field: "acceptance", before: [], after: [{ cmd: ["node", "--test", "tests/record.test.js"] }] },
  ] }] }} busy={false} onApprove={vi.fn()} />);
  expect(screen.getByText("局部任务修订：1 个任务需确认修改")).toBeTruthy();
  expect(screen.getByText("任务说明与契约")).toBeTruthy();
  expect(screen.getByText("amount_cents stays in integer cents")).toBeTruthy();
  expect(screen.getByText("允许写入的文件")).toBeTruthy();
  expect(screen.getByText("验收命令与断言")).toBeTruthy();
  expect(screen.queryByTestId("approve-rework-plan")).toBeNull();
});

it("requires an explicit choice to carry previous credits and resets it for another candidate", () => {
  const approve = vi.fn();
  const props = { busy: false, onApprove: approve };
  const data = { ...preview, candidate: { candidate_id: "A", status: "pending", gate_id: "GA",
    gate_status: "pending", run_revision: 12, carryable_credits: { T1: 5000000 } } };
  const { rerender } = render(<ReworkPlanActions {...props} preview={data} />);
  const option = screen.getByRole("checkbox") as HTMLInputElement;
  expect(option.checked).toBe(false);
  fireEvent.click(option);
  fireEvent.click(screen.getByTestId("approve-rework-plan"));
  expect(approve).toHaveBeenCalledWith("GA", 12, true);
  rerender(<ReworkPlanActions {...props} preview={{ ...data, candidate: { ...data.candidate, candidate_id: "B" } }} />);
  expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
});
