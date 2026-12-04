import type { RunTask, TaskAssignment } from "../../api/types";
import type { TaskInputConstraints } from "./InputConstraintsPanel";

/**
 * Task row shared by the project page shell and the /workstation tabs.
 *
 * Besides the progress summary it keeps the persisted, read-only task-card
 * inputs (role / depends_on / write_set / acceptance / description / module /
 * parent / points / budget) and the frozen context state of the last attempt,
 * so the 任务 tab shows real input instead of an in-memory note.
 */
export type WorkstationTask = TaskInputConstraints & {
  progress: number;
  /** Raw backend task state (e.g. running / done / ready); never re-encoded. */
  status: string;
  /** Task-level revision: the CAS source for control and assignment writes. */
  revision?: number;
  /** A1 dispatch overlay; null when unassigned. Execution stays role-scoped. */
  assignment?: TaskAssignment | null;
  needsReconciliation?: boolean;
};

export function progressForState(state: string): number {
  if (state === "done") return 100;
  if (state === "running" || state === "verifying") return 40;
  return 0;
}

/**
 * Map the backend task list without inventing states. Card/attempt fields are
 * copied only when the payload actually carries them, so a minimal task row
 * stays minimal instead of gaining misleading defaults.
 */
export function mapTasks(tasks: RunTask[]): WorkstationTask[] {
  return (Array.isArray(tasks) ? tasks : []).map((task) => {
    const card = (task.card || {}) as Record<string, unknown>;
    const attempt =
      task && typeof (task as Record<string, unknown>).attempt === "object" && (task as Record<string, unknown>).attempt
        ? ((task as Record<string, unknown>).attempt as Record<string, unknown>)
        : null;
    const mapped: WorkstationTask = {
      code: String(task.code),
      title: String(card.title || task.code),
      progress: progressForState(String(task.state)),
      status: String(task.state),
    };
    if (typeof task.revision === "number") mapped.revision = task.revision;
    if (task.needs_reconciliation === true) {
      mapped.needsReconciliation = true;
      mapped.progress = 0;
    }
    if ("assignment" in task) {
      const assignment = (task as Record<string, unknown>).assignment;
      mapped.assignment =
        assignment && typeof assignment === "object" ? (assignment as TaskAssignment) : null;
    }
    if (Array.isArray(card.depends_on)) mapped.dependsOn = card.depends_on.map(String);
    if (typeof card.role === "string") mapped.role = card.role;
    if (Array.isArray(card.write_set)) mapped.writeSet = card.write_set.map(String);
    if (typeof card.description === "string") mapped.description = card.description;
    if (typeof card.module === "string") mapped.module = card.module;
    if (typeof card.parent === "string") mapped.parent = card.parent;
    if (typeof card.points === "number") mapped.points = card.points;
    if (Array.isArray(card.acceptance)) {
      mapped.acceptance = card.acceptance.map((item: any) => ({
        cmd: Array.isArray(item?.cmd) ? item.cmd.map(String) : item?.cmd != null ? String(item.cmd) : undefined,
        passCriteria: item?.pass_criteria != null ? String(item.pass_criteria) : undefined,
        fromCriterion: item?.from_criterion != null ? String(item.from_criterion) : undefined,
      }));
    }
    if (card.budget && typeof card.budget === "object") {
      const budget = card.budget as Record<string, unknown>;
      mapped.budget = {
        max_tool_steps: typeof budget.max_tool_steps === "number" ? budget.max_tool_steps : undefined,
        max_tokens: typeof budget.max_tokens === "number" ? budget.max_tokens : undefined,
        max_seconds: typeof budget.max_seconds === "number" ? budget.max_seconds : undefined,
      };
    }
    if (attempt) {
      if (typeof attempt.context_injected === "boolean") mapped.contextInjected = attempt.context_injected;
      if (typeof attempt.execution_path === "string") mapped.executionPath = attempt.execution_path;
      if (typeof attempt.skill_bundle_hash === "string") mapped.skillBundleHash = attempt.skill_bundle_hash;
    }
    return mapped;
  });
}
