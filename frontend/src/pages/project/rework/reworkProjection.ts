import type {
  ReworkArtifactRef,
  ReworkFeedbackEdgeData,
  ReworkImpact,
  ReworkProblem,
  ReworkProblemState,
  ReworkRoute,
} from "../../../api/types";

/**
 * Pure rework projection helpers. No fetch, no state writes, no optimistic
 * mutation: the backend projection is authoritative and these functions only
 * shape it for rendering.
 */

export const CLOSED_PROBLEM_STATES: ReworkProblemState[] = ["resolved", "rejected", "accepted_risk"];

/** Bind a review entry to its gate, never to the first historical task failure. */
export function reviewProblemForGate(
  problems: ReworkProblem[],
  payload: { task?: string; rework_problem_id?: string; problem_id?: string; local_revision_required?: boolean },
  candidateProblemId?: string,
): ReworkProblem | undefined {
  const explicitId = candidateProblemId || payload.rework_problem_id || payload.problem_id;
  if (explicitId) return problems.find(problem => problem.problem_id === explicitId);
  if (!payload.task) return undefined;
  const matching = problems.filter(problem => !CLOSED_PROBLEM_STATES.includes(problem.workflow_state)
    && problem.source_refs?.some(ref => ref.kind === "task" && ref.id === payload.task));
  const revisions = payload.local_revision_required ? matching.filter(problem => problem.kind === "plan_gap") : [];
  return [...(revisions.length ? revisions : matching)].sort((a, b) =>
    (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0)
    || (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0)
    || b.revision - a.revision)[0];
}

export const PROBLEM_STATE_LABELS: Record<ReworkProblemState, string> = {
  reported: "已报告",
  diagnosing: "诊断中",
  needs_triage: "待补证据",
  planned: "已定方案",
  needs_decision: "待决定",
  fixing: "修复中",
  reverifying: "复验中",
  deferred: "已暂缓",
  rejected: "已拒绝",
  resolved: "已解决",
  accepted_risk: "接受风险",
};

export const ROUTE_LABELS: Record<ReworkRoute, string> = {
  discussion_revision: "回到讨论修订",
  spec_change: "需求变更 CR",
  design_change: "设计变更 CR",
  plan_rework: "局部 PLAN 重排",
  task_repair: "同基线任务修复",
  test_repair: "测试修复",
  environment_retry: "环境重试",
  merge_resolution: "冲突解决",
  wait_dependency: "等待关联问题",
  manual_triage: "人工分诊",
};

export function isClosed(problem: Pick<ReworkProblem, "workflow_state">): boolean {
  return CLOSED_PROBLEM_STATES.includes(problem.workflow_state);
}

export function sortProblems(problems: ReworkProblem[]): ReworkProblem[] {
  const rank: Record<string, number> = { blocker: 0, major: 1, minor: 2, info: 3 };
  return [...problems].sort((left, right) => {
    const closed = Number(isClosed(left)) - Number(isClosed(right));
    if (closed !== 0) return closed;
    const severity = (rank[left.severity] ?? 9) - (rank[right.severity] ?? 9);
    if (severity !== 0) return severity;
    return String(right.updated_at).localeCompare(String(left.updated_at));
  });
}

export function problemCounts(problems: ReworkProblem[]): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const problem of problems) {
    counts[problem.workflow_state] = (counts[problem.workflow_state] || 0) + 1;
  }
  return counts;
}

/**
 * Task validity is separate from task state. A stale result is "needs redo",
 * never "skipped"; skipped is only an explicit product decision.
 */
export function taskValidity(task: { state?: string; rawState?: string; valid?: boolean }): "valid" | "stale" | "skipped" {
  const state = String(task.rawState || task.state || "");
  if (state === "skipped" || state === "cancelled") return "skipped";
  if (state === "stale" || task.valid === false) return "stale";
  return "valid";
}

export function effectiveCompletion(tasks: { state?: string; rawState?: string; valid?: boolean }[]): {
  completed: number;
  effectiveTotal: number;
  historicalCompleted: number;
  stale: number;
  skipped: number;
  ratio: number;
} {
  let completed = 0;
  let historicalCompleted = 0;
  let stale = 0;
  let skipped = 0;
  for (const task of tasks) {
    const validity = taskValidity(task);
    const done = String(task.rawState || task.state || "") === "done";
    if (done) historicalCompleted += 1;
    if (validity === "skipped") {
      skipped += 1;
      continue;
    }
    if (validity === "stale") {
      stale += 1;
      continue;
    }
    if (done) completed += 1;
  }
  const effectiveTotal = Math.max(0, tasks.length - skipped);
  return {
    completed,
    effectiveTotal,
    historicalCompleted,
    stale,
    skipped,
    ratio: effectiveTotal === 0 ? 0 : completed / effectiveTotal,
  };
}

export function feedbackEdgesFromProblems(problems: ReworkProblem[], activeOnly = true): ReworkFeedbackEdgeData[] {
  const edges: ReworkFeedbackEdgeData[] = [];
  for (const problem of problems) {
    if (activeOnly && isClosed(problem)) continue;
    const targets: ReworkArtifactRef[] = problem.route_plan?.target_refs?.length
      ? problem.route_plan.target_refs
      : problem.source_refs;
    if (!targets.length) continue;
    const source: ReworkArtifactRef = problem.source_refs[0] || { kind: "module", id: problem.problem_id };
    for (const target of targets) {
      edges.push({
        id: `feedback:${problem.problem_id}:${target.kind}:${target.id}`,
        problem_id: problem.problem_id,
        source_ref: source,
        target_ref: target,
        state: problem.workflow_state,
        label: problem.title || problem.detail.slice(0, 40),
      });
    }
  }
  return edges;
}

export function highlightFromImpact(impact: ReworkImpact | null | undefined): Record<string, "redo" | "reverify" | "wait"> {
  const result: Record<string, "redo" | "reverify" | "wait"> = {};
  if (!impact) return result;
  for (const code of impact.redo || []) result[code] = "redo";
  for (const code of impact.reverify || []) result[code] = "reverify";
  for (const code of impact.wait || []) result[code] = "wait";
  return result;
}

export function impactSummary(impact: ReworkImpact | null | undefined): string {
  if (!impact) return "尚未计算影响";
  const parts = [
    `重做 ${impact.redo.length}`,
    `复验 ${impact.reverify.length}`,
    `等待 ${impact.wait.length}`,
  ];
  if (impact.unknown.length) parts.push(`待诊断 ${impact.unknown.length}`);
  return parts.join(" · ");
}

/**
 * A 409 means the client's snapshot is old. Refresh and force a new check;
 * never re-send the previous approval automatically.
 */
export function revisionConflictAction(error: { status?: number; category?: string } | null): "refresh" | "retry" | "none" {
  if (!error) return "none";
  if (error.status === 409 || error.category === "revision_conflict" || error.category === "baseline_stale") {
    return "refresh";
  }
  return "none";
}

export function decisionEnabled(problem: ReworkProblem, actorKind: "human" | "bot"): boolean {
  if (actorKind !== "human") return false;
  return ["needs_decision", "planned", "diagnosing", "needs_triage"].includes(problem.workflow_state);
}

export function executeEnabled(problem: ReworkProblem, actorKind: "human" | "bot"): boolean {
  if (actorKind !== "human") return false;
  return problem.workflow_state === "planned" && Boolean(problem.latest_decision_id);
}

export function attemptPurpose(task: { attempt?: { purpose?: string }; rework_purpose?: string } | null | undefined): string {
  return String(task?.attempt?.purpose || task?.rework_purpose || "execute");
}

export function blockerOwners(problemId: string, blockers: { problem_id: string; owner_kind: string; owner_id: string; task_code: string }[]): string[] {
  return blockers
    .filter((blocker) => blocker.problem_id === problemId || blocker.task_code === "")
    .map((blocker) => `${blocker.owner_kind}:${blocker.owner_id}`);
}
