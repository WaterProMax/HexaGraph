import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReworkDetailResponse, ReworkProblem } from "../../../api/types";
import { ReworkDetailPanel } from "./ReworkDetailPanel";

function problem(overrides: Partial<ReworkProblem> = {}): ReworkProblem {
  return {
    problem_id: "P-1",
    run_id: "R-1",
    project_id: "PR-1",
    kind: "implementation_defect",
    workflow_state: "reverifying",
    severity: "blocker",
    title: "接口字段不一致",
    detail: "实现与 C-02 不一致",
    source_refs: [{ kind: "task", id: "T-01" }],
    source_attempt: "A-1",
    baseline_hashes: {},
    observed_commit: "",
    evidence_refs: ["file://log"],
    signature: "sig",
    revision: 5,
    schema_version: 1,
    task_code: "T-01",
    module_id: "M1",
    related_requirement_id: null,
    legacy_unbound: false,
    route_plan: {
      rule_id: "R-CODE",
      route: "task_repair",
      target_refs: [{ kind: "task", id: "T-01" }],
      owner_role: "coder",
      impact: { redo: ["T-01"], reverify: ["T-02"], wait: [], unaffected: [], unknown: [], reasons: {}, paths: [], target_refs: [] },
      required_approvals: [],
      resume_checks: [{ kind: "check", id: "T-01:0" }],
      reason: "C-02",
      input_revision: 4,
      baseline_hashes: {},
      policy_version: "1",
      auto_executable: false,
      rule_hits: [],
    },
    created_at: "2026-12-10T00:00:00+00:00",
    updated_at: "2026-12-10T00:00:00+00:00",
    ...overrides,
  };
}

afterEach(cleanup);

describe("ReworkDetailPanel", () => {
  it("renders symptom, rule/target, impact and recovery point", () => {
    const { container } = render(<ReworkDetailPanel problem={problem()} />);
    expect(container.textContent).toContain("实现与 C-02 不一致");
    expect(container.textContent).toContain("R-CODE");
    expect(container.textContent).toContain("task:T-01");
    expect(container.textContent).toContain("check:T-01:0");
    expect(screen.getByTestId("rework-detail")).toBeTruthy();
  });

  it("locates a task target", () => {
    const onLocate = vi.fn();
    render(<ReworkDetailPanel problem={problem()} onLocateTask={onLocate} />);
    screen.getByText("task:T-01").click();
    expect(onLocate).toHaveBeenCalledWith("T-01");
  });

  it("shows attempt history and the latest verification without closing", () => {
    const detail: Partial<ReworkDetailResponse> = {
      executions: [
        {
          execution_id: "E-1",
          problem_id: "P-1",
          decision_id: "D-1",
          repair_task_codes: ["T-01"],
          attempt_ids: ["A-1"],
          candidate_id: "",
          generation: "g",
          round: 1,
          status: "succeeded",
          error: "",
          created_at: "2026-12-10T00:00:00+00:00",
          updated_at: "2026-12-10T00:00:00+00:00",
        },
      ],
      verifications: [
        {
          verification_id: "V-1",
          problem_id: "P-1",
          rework_id: "E-1",
          check_id: "T-01:0",
          task_code: "T-01",
          attempt_id: "A-1",
          baseline_hashes: {},
          input_fingerprint: "i",
          integration_sha: "sha",
          evidence_refs: ["file://log"],
          result: "skipped",
          reviewer: "bot",
          reviewer_kind: "bot",
          covers: [],
          detail: "",
          verified_at: "2026-12-10T00:00:00+00:00",
        },
      ],
      blockers: [],
      diagnoses: [],
      decisions: [],
    };
    const { container } = render(<ReworkDetailPanel problem={problem()} detail={detail} />);
    expect(container.textContent).toContain("第 1 轮");
    expect(container.textContent).toContain("skipped");
    expect(container.textContent).toContain("复验中");
  });
});
describe("ReworkDetailPanel independent verification", () => {
  const succeeded = {
    execution_id: "E-1", problem_id: "P-1", decision_id: "D-1",
    repair_task_codes: ["T-01"], attempt_ids: ["A-1"], candidate_id: "",
    generation: "g", round: 1, status: "succeeded" as const, error: "",
    created_at: "2026-12-10T00:00:00+00:00", updated_at: "2026-12-10T00:00:00+00:00",
  };
  const failedVerification = {
    verification_id: "V-1", problem_id: "P-1", rework_id: "E-1",
    check_id: "T-01:acceptance", task_code: "T-01", attempt_id: "A-1",
    baseline_hashes: {}, input_fingerprint: "i", integration_sha: "sha",
    evidence_refs: ["file://failed.log"], result: "failed" as const,
    reviewer: "automation-independent-checks", reviewer_kind: "automation" as const,
    covers: ["target"], detail: "acceptance failed",
    verified_at: "2026-12-10T00:00:00+00:00",
  };

  it("shows fresh verification pending after successful repair and submits intent", () => {
    const onVerify = vi.fn();
    render(<ReworkDetailPanel
      problem={problem({ workflow_state: "fixing" })}
      detail={{ executions: [succeeded], verifications: [], blockers: [], diagnoses: [], decisions: [] }}
      onVerify={onVerify}
    />);
    expect(screen.getByTestId("rework-verification-status").textContent).toContain("修复已完成，等待独立复验");
    expect(screen.queryByText(/标记.*通过/)).toBeNull();
    fireEvent.click(screen.getByTestId("rework-start-verification"));
    expect(onVerify).toHaveBeenCalledTimes(1);
  });

  it("shows failed verification with explicit retry instead of release", () => {
    const onRetry = vi.fn();
    render(<ReworkDetailPanel
      problem={problem({ workflow_state: "diagnosing" })}
      detail={{ executions: [succeeded], verifications: [failedVerification], blockers: [], diagnoses: [], decisions: [] }}
      onRetryVerification={onRetry}
    />);
    expect(screen.getByTestId("rework-verification-status").textContent).toContain("复验未通过");
    fireEvent.click(screen.getByTestId("rework-retry-verification"));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("shows released state only after verification passed", () => {
    render(<ReworkDetailPanel
      problem={problem({ workflow_state: "resolved" })}
      detail={{ executions: [succeeded], verifications: [{ ...failedVerification, result: "passed" }], blockers: [], diagnoses: [], decisions: [] }}
    />);
    expect(screen.getByTestId("rework-verification-status").textContent).toContain("复验通过，已解除阻塞");
  });

  it("offers independent verification for an adopted plan-gap revision without a repair execution", () => {
    const onVerify = vi.fn();
    render(<ReworkDetailPanel
      problem={problem({ kind: "plan_gap", workflow_state: "fixing", route_plan: undefined })}
      detail={{ executions: [], verifications: [], blockers: [], diagnoses: [], decisions: [] }}
      hasAdoptedPlan
      onVerify={onVerify}
    />);
    expect(screen.getByTestId("rework-verification-status").textContent).toContain("修复计划已采用，等待独立复验");
    fireEvent.click(screen.getByTestId("rework-start-verification"));
    expect(onVerify).toHaveBeenCalledTimes(1);
  });

  it("keeps plan-gap without an adopted revision in waiting state", () => {
    render(<ReworkDetailPanel
      problem={problem({ kind: "plan_gap", workflow_state: "fixing", route_plan: undefined })}
      detail={{ executions: [], verifications: [], blockers: [], diagnoses: [], decisions: [] }}
    />);
    expect(screen.getByTestId("rework-verification-status").textContent).toContain("等待修复执行");
    expect(screen.queryByTestId("rework-start-verification")).toBeNull();
  });

  it("shows the server-derived narrow scope and confirms reverify authorization explicitly", () => {
    const onConfirm = vi.fn();
    const scope = {
      problem_id: "P-1", run_id: "R-1", project_id: "PR-1", problem_revision: 3, run_revision: 7,
      problem_state: "fixing" as const, latest_execution_id: "E-1", plan_hash: "abcdef1234567890",
      baseline_hashes: {}, task_codes: ["T-01"], check_ids: ["T-01:acceptance"], profile: "legacy",
      budget_limit: 500, budget_used: 100, budget_total: 1000,
    };
    render(<ReworkDetailPanel
      problem={problem({ workflow_state: "fixing" })}
      detail={{ executions: [succeeded], verifications: [], blockers: [], diagnoses: [], decisions: [] }}
      authorizationRequired
      authorizationScope={scope}
      onConfirmReverifyAuthorization={onConfirm}
    />);
    expect(screen.getByTestId("rework-verification-status").textContent).toContain("等待授权");
    expect(screen.getByTestId("rework-authorization-scope").textContent).toContain("T-01");
    expect(screen.getByTestId("rework-authorization-scope").textContent).toContain("T-01:acceptance");
    expect(screen.getByTestId("rework-authorization-scope").textContent).toContain("500");
    fireEvent.click(screen.getByTestId("rework-confirm-reverify-authorization"));
    expect(onConfirm).toHaveBeenCalledWith(scope);
  });

  it("disables verification intent while a check is already in flight", () => {
    render(<ReworkDetailPanel
      problem={problem({ workflow_state: "reverifying" })}
      detail={{ executions: [succeeded], verifications: [], blockers: [], diagnoses: [], decisions: [] }}
      verifying
      onVerify={vi.fn()}
    />);
    expect(screen.getByTestId("rework-verification-status").textContent).toContain("正在复验");
    expect((screen.getByTestId("rework-start-verification") as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("ReworkDetailPanel reconciliation", () => {
  it("offers explicit reconciliation for an unknown execution", () => {
    const onReconcile = vi.fn();
    const detail: Partial<ReworkDetailResponse> = {
      executions: [
        {
          execution_id: "E-unknown",
          problem_id: "P-1",
          decision_id: "D-1",
          repair_task_codes: ["T-01"],
          attempt_ids: [],
          candidate_id: "",
          generation: "g",
          round: 2,
          status: "unknown",
          error: "crashed",
          created_at: "2026-12-10T00:00:00+00:00",
          updated_at: "2026-12-10T00:00:00+00:00",
        },
      ],
      verifications: [],
      blockers: [],
      diagnoses: [],
      decisions: [],
    };
    render(<ReworkDetailPanel problem={problem()} detail={detail} onReconcile={onReconcile} />);
    fireEvent.click(screen.getByText("标记失败待重试"));
    expect(onReconcile).toHaveBeenCalledWith("mark_failed");
  });
});
