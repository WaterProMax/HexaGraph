import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReworkProblem } from "../../../api/types";
import { SingleTaskAuthorizationPanel } from "./SingleTaskAuthorizationPanel";

const problem: ReworkProblem = {
  problem_id: "P-1", run_id: "R-1", project_id: "PR-1",
  kind: "implementation_defect", workflow_state: "planned", severity: "major",
  title: "T-01 code defect", detail: "max tool steps", source_refs: [{ kind: "task", id: "T01" }],
  source_attempt: "A-1", baseline_hashes: {}, observed_commit: "", evidence_refs: ["file://x"],
  signature: "sig", revision: 3, schema_version: 1, task_code: "T01", module_id: "M1",
  related_requirement_id: null, legacy_unbound: false,
  created_at: "2026-12-10T00:00:00+00:00", updated_at: "2026-12-10T00:00:00+00:00",
};

afterEach(cleanup);

describe("SingleTaskAuthorizationPanel", () => {
  it("approves and starts with separate explicit actions", () => {
    const onApprove = vi.fn();
    const onStart = vi.fn();
    render(<SingleTaskAuthorizationPanel
      problem={problem}
      authorizations={[{
        authorization_id: "AUTH-1", status: "approved", operator: "owner", problem_id: "P-1",
        task_code: "T01", purpose: "task_repair", decision_id: "D-1",
        task_budget_limit: 1_500_000, created_at: 1, expires_at: 9999999999,
        budget: {
          base_limit: 3_000_000, approved_extra: 0, policy_limit: 3_000_000,
          authorization_limit: 1_500_000, effective_limit: 1_500_000, used: 736_754, remaining: 763_246,
        },
      }]}
      planHash="p" onApprove={onApprove} onStart={onStart} onRevoke={vi.fn()}
    />);
    expect(screen.getByTestId("single-task-budget").textContent).toContain("763,246");
    expect(screen.getByTestId("single-task-budget").textContent).toContain("1,500,000");
    expect(onApprove).not.toHaveBeenCalled();
    expect(onStart).not.toHaveBeenCalled();

    const approve = screen.getByTestId("single-task-approve") as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    fireEvent.change(screen.getByTestId("single-task-budget-limit"), { target: { value: "1500000" } });
    fireEvent.change(screen.getByTestId("single-task-reason"), { target: { value: "只修复 T01 一次" } });
    fireEvent.click(screen.getByTestId("single-task-confirm"));
    expect(approve.disabled).toBe(false);
    fireEvent.click(approve);
    expect(onApprove).toHaveBeenCalledWith(expect.objectContaining({
      task_code: "T01", task_budget_limit: 1_500_000, confirm_single_task_execution: true,
    }));
    expect(onStart).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("single-task-start"));
    expect(onStart).toHaveBeenCalledWith("AUTH-1");
  });

  it("shows no action for a bot or without a human approval", () => {
    const onApprove = vi.fn();
    render(<SingleTaskAuthorizationPanel problem={problem} authorizations={[]} planHash="p"
      actorKind="bot" onApprove={onApprove} onStart={vi.fn()} onRevoke={vi.fn()} />);
    expect((screen.getByTestId("single-task-approve") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByTestId("single-task-start")).toBeNull();
  });
});
