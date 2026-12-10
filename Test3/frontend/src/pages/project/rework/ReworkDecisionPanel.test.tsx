import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReworkProblem, ReworkRoutePlan } from "../../../api/types";
import { ReworkDecisionPanel } from "./ReworkDecisionPanel";

function problem(overrides: Partial<ReworkProblem> = {}): ReworkProblem {
  return {
    problem_id: "P-1",
    run_id: "R-1",
    project_id: "PR-1",
    kind: "implementation_defect",
    workflow_state: "needs_decision",
    severity: "blocker",
    title: "接口字段不一致",
    detail: "实现与 C-02 不一致",
    source_refs: [{ kind: "task", id: "T-01" }],
    source_attempt: "A-1",
    baseline_hashes: {},
    observed_commit: "",
    evidence_refs: ["file://log"],
    signature: "sig",
    revision: 3,
    schema_version: 1,
    task_code: "T-01",
    module_id: "M1",
    related_requirement_id: null,
    legacy_unbound: false,
    latest_decision_id: "D-1",
    created_at: "2026-12-10T00:00:00+00:00",
    updated_at: "2026-12-10T00:00:00+00:00",
    ...overrides,
  };
}

const plan: ReworkRoutePlan = {
  rule_id: "R-CODE",
  route: "task_repair",
  target_refs: [{ kind: "task", id: "T-01" }],
  owner_role: "coder",
  impact: { redo: ["T-01"], reverify: [], wait: [], unaffected: [], unknown: [], reasons: {}, paths: [], target_refs: [] },
  required_approvals: [],
  resume_checks: [],
  reason: "C-02",
  input_revision: 2,
  baseline_hashes: {},
  policy_version: "1",
  auto_executable: false,
  rule_hits: [],
};

afterEach(cleanup);

describe("ReworkDecisionPanel", () => {
  it("requires a reason before approving", () => {
    const onDecide = vi.fn();
    render(<ReworkDecisionPanel problem={problem()} plan={plan} onDecide={onDecide} />);
    const approve = screen.getByText("批准路线").closest("button")!;
    expect(approve.disabled).toBe(true);
    fireEvent.change(screen.getByTestId("rework-reason"), { target: { value: "同基线修复" } });
    expect(approve.disabled).toBe(false);
    fireEvent.click(approve);
    expect(onDecide).toHaveBeenCalledWith("approve", "同基线修复");
  });

  it("shows the policy-derived route and approval state", () => {
    render(<ReworkDecisionPanel problem={problem()} plan={plan} />);
    expect(screen.getByTestId("rework-proposed-route").textContent).toContain("R-CODE");
    expect(screen.getByTestId("rework-proposed-route").textContent).toContain("需人工批准");
  });

  it("offers explicit evidence and defer actions, not silent resolution", () => {
    const onDecide = vi.fn();
    render(<ReworkDecisionPanel problem={problem()} plan={plan} onDecide={onDecide} />);
    fireEvent.change(screen.getByTestId("rework-reason"), { target: { value: "补日志" } });
    fireEvent.click(screen.getByText("补证据"));
    expect(onDecide).toHaveBeenCalledWith("request_evidence", "补日志");
    fireEvent.click(screen.getByText("暂缓"));
    expect(onDecide).toHaveBeenCalledWith("defer", "补日志");
  });

  it("disables actions for a bot and explains why", () => {
    render(<ReworkDecisionPanel problem={problem()} plan={plan} actorKind="bot" />);
    expect(screen.getByText("批准路线").closest("button")!.disabled).toBe(true);
    expect(screen.getByTestId("rework-decision").textContent).toContain("Bot 只能报告");
  });

  it("shows a 409 refresh action instead of resending an old approval", () => {
    const onRefresh = vi.fn();
    render(
      <ReworkDecisionPanel
        problem={problem()}
        plan={plan}
        error="版本已过期"
        onRefresh={onRefresh}
      />,
    );
    fireEvent.click(screen.getByText("刷新状态"));
    expect(onRefresh).toHaveBeenCalled();
  });

  it("only enables execute after an approval exists", () => {
    const { rerender } = render(
      <ReworkDecisionPanel
        problem={problem({ workflow_state: "planned", latest_decision_id: "" })}
        plan={plan}
      />,
    );
    const execute = screen.getByTestId("rework-execute") as HTMLButtonElement;
    expect(execute.disabled).toBe(true);
    rerender(
      <ReworkDecisionPanel
        problem={problem({ workflow_state: "planned", latest_decision_id: "D-1" })}
        plan={plan}
      />,
    );
    expect((screen.getByTestId("rework-execute") as HTMLButtonElement).disabled).toBe(false);
  });
});