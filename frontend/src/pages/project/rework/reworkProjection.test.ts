import { describe, expect, it } from "vitest";
import type { ReworkImpact, ReworkProblem } from "../../../api/types";
import {
  attemptPurpose,
  decisionEnabled,
  effectiveCompletion,
  executeEnabled,
  feedbackEdgesFromProblems,
  highlightFromImpact,
  impactSummary,
  isClosed,
  problemCounts,
  revisionConflictAction,
  reviewProblemForGate,
  sortProblems,
  taskValidity,
} from "./reworkProjection";

function problem(overrides: Partial<ReworkProblem> = {}): ReworkProblem {
  return {
    problem_id: "P-1",
    run_id: "R-1",
    project_id: "PR-1",
    kind: "implementation_defect",
    workflow_state: "fixing",
    severity: "major",
    title: "接口不一致",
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
    route_plan: {
      rule_id: "R-CODE",
      route: "task_repair",
      target_refs: [{ kind: "task", id: "T-01" }],
      owner_role: "coder",
      impact: emptyImpact(),
      required_approvals: [],
      resume_checks: [],
      reason: "x",
      input_revision: 2,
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

function emptyImpact(): ReworkImpact {
  return { redo: [], reverify: [], wait: [], unaffected: [], unknown: [], reasons: {}, paths: [], target_refs: [] };
}

describe("reworkProjection", () => {
  it("opens the latest local revision instead of a recovered historical code failure", () => {
    const old = problem({ problem_id: "old", kind: "implementation_defect", workflow_state: "fixing", updated_at: "2026-12-11T23:00:00+08:00" });
    const latest = problem({ problem_id: "latest", kind: "plan_gap", workflow_state: "needs_decision", created_at: "2026-12-11T22:00:00+08:00" });
    expect(reviewProblemForGate([old, latest], { task: "T-01", local_revision_required: true })?.problem_id).toBe("latest");
    expect(reviewProblemForGate([old, latest], { task: "T-01" })?.problem_id).toBe("latest");
  });

  it("keeps a frozen candidate or explicit gate problem binding instead of choosing a newer unrelated problem", () => {
    const bound = problem({ problem_id: "bound" });
    const latest = problem({ problem_id: "latest", created_at: "2026-12-12T00:00:00+08:00" });
    expect(reviewProblemForGate([bound, latest], { task: "T-01", problem_id: "bound" })?.problem_id).toBe("bound");
    expect(reviewProblemForGate([bound, latest], { task: "T-01" }, "bound")?.problem_id).toBe("bound");
    expect(reviewProblemForGate([latest], { task: "T-01", problem_id: "bound" })).toBeUndefined();
  });

  it("does not open a resolved or different task's problem for a current review gate", () => {
    expect(reviewProblemForGate([problem({ workflow_state: "resolved" }), problem({ source_refs: [{ kind: "task", id: "OTHER" }] })],
      { task: "T-01", local_revision_required: true })).toBeUndefined();
  });
  it("keeps stale separate from skipped in completion statistics", () => {
    const tasks = [
      { state: "done" },
      { state: "done", valid: false },
      { state: "skipped" },
      { state: "ready" },
    ];
    const stats = effectiveCompletion(tasks);
    expect(stats.completed).toBe(1);
    expect(stats.historicalCompleted).toBe(2);
    expect(stats.stale).toBe(1);
    expect(stats.skipped).toBe(1);
    expect(stats.effectiveTotal).toBe(3);
  });

  it("classifies task validity without inventing skips", () => {
    expect(taskValidity({ state: "stale" })).toBe("stale");
    expect(taskValidity({ state: "skipped" })).toBe("skipped");
    expect(taskValidity({ state: "done" })).toBe("valid");
  });

  it("sorts active blocker problems first", () => {
    const ordered = sortProblems([
      problem({ problem_id: "P-done", workflow_state: "resolved", severity: "blocker" }),
      problem({ problem_id: "P-minor", severity: "minor" }),
      problem({ problem_id: "P-blocker", severity: "blocker" }),
    ]);
    expect(ordered.map((item) => item.problem_id)).toEqual(["P-blocker", "P-minor", "P-done"]);
  });

  it("counts states separately", () => {
    expect(problemCounts([problem(), problem({ problem_id: "P-2", workflow_state: "resolved" })])).toEqual({
      fixing: 1,
      resolved: 1,
    });
  });

  it("derives stable feedback ids from identity, not array index", () => {
    const edges = feedbackEdgesFromProblems([problem()]);
    expect(edges).toHaveLength(1);
    expect(edges[0].id).toBe("feedback:P-1:task:T-01");
  });

  it("does not draw feedback for a closed problem by default", () => {
    expect(feedbackEdgesFromProblems([problem({ workflow_state: "resolved" })])).toEqual([]);
    expect(feedbackEdgesFromProblems([problem({ workflow_state: "resolved" })], false)).toHaveLength(1);
  });

  it("merges impact buckets for graph highlighting", () => {
    const impact = { ...emptyImpact(), redo: ["T-1"], reverify: ["T-2"], wait: ["T-3"], unknown: ["T-4"] };
    expect(highlightFromImpact(impact)).toEqual({ "T-1": "redo", "T-2": "reverify", "T-3": "wait" });
    expect(impactSummary(impact)).toContain("待诊断 1");
  });

  it("treats a 409 as refresh, never an automatic replay", () => {
    expect(revisionConflictAction({ status: 409 })).toBe("refresh");
    expect(revisionConflictAction({ category: "baseline_stale" })).toBe("refresh");
    expect(revisionConflictAction({ status: 500 })).toBe("none");
  });

  it("disables bot decisions and executions", () => {
    expect(decisionEnabled(problem({ workflow_state: "needs_decision" }), "bot")).toBe(false);
    expect(decisionEnabled(problem({ workflow_state: "needs_decision" }), "human")).toBe(true);
    expect(executeEnabled(problem({ workflow_state: "planned" }), "human")).toBe(false);
    expect(executeEnabled(problem({ workflow_state: "planned", latest_decision_id: "D-1" }), "human")).toBe(true);
  });

  it("reads attempt purpose separately from task state", () => {
    expect(attemptPurpose({ attempt: { purpose: "repair" } })).toBe("repair");
    expect(attemptPurpose({})).toBe("execute");
  });

  it("knows closed states", () => {
    expect(isClosed(problem({ workflow_state: "accepted_risk" }))).toBe(true);
    expect(isClosed(problem({ workflow_state: "reverifying" }))).toBe(false);
  });
});
