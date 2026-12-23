import { useEffect, useRef, useState } from "react";
import { ApiError, api } from "../../api/client";
import type { TaskAssignment } from "../../api/types";
import type { TeamMember } from "./TeamStrip";

/**
 * A2: one task's dispatch select, shared by the project board and the
 * `/workstation/:runId` graph dock/details.
 *
 * This is a classroom-visible annotation. Execution and role memory stay
 * role-scoped (`run_id + task_code + role`); the assignee never changes the
 * scheduler, the model slot or the key used to run the task.
 *
 * The CAS source is the *task* revision (same as task control), never
 * `assignment.revision`.
 */

const READ_ONLY_RUN_STATES = new Set(["done", "terminated"]);

export const ASSIGNMENT_SEMANTICS_NOTE =
  "角色自动调度时匹配项目 Bot 并记录负责人，保留手动指定。角色决定执行槽位与角色记忆，派发不会改记忆主语，也不会改成按该 Bot 的密钥执行。";

/** Shorter copy for the graph dock, keeping the same honesty (memory/key/scheduler). */
export const ASSIGNMENT_SEMANTICS_NOTE_COMPACT =
  "调度时自动记录 Bot 负责人；手动指定优先，不改记忆主语或模型密钥。";

export type TaskAssignmentControlProps = {
  runId?: string;
  taskCode: string;
  /** Task-level revision: the CAS source for the next write. */
  taskRevision?: number;
  assignment?: TaskAssignment | null;
  members?: TeamMember[];
  actorBotId?: string;
  /** Defaults to false: an unknown actor never gets write controls. */
  actorIsLeader?: boolean;
  /** Run status; done/terminated makes dispatch read-only. */
  runStatus?: string;
  /** Static snapshot project: disable before the request, never rely on a 409. */
  staticReadOnly?: boolean;
  /** Extra read-only reason (e.g. a retired run); disables without a static message. */
  readOnly?: boolean;
  /** Dense layout for the graph dock. */
  compact?: boolean;
  /** Render the full honesty note beside the control (workstation dock/details). */
  showNote?: boolean;
  /** Render the error/conflict message inside the control. */
  showError?: boolean;
  /** Explain why the control is read-only for the current actor. */
  showPermissionHint?: boolean;
  /** Hide the visible 派发给 label in dense rows; the select keeps its aria-label. */
  hideLabel?: boolean;
  className?: string;
  /** The host owns the notice area (the project board): forward the message up. */
  onNotice?: (message: string) => void;
  /** Report the server-owned assignment and task revision after a write. */
  onAssigned?: (assignment: TaskAssignment | null, revision: number) => void;
  /** Conflict recovery: hand the fresh task list to a host that owns several rows. */
  onTasksRefresh?: (rows: unknown[]) => void;
  onRefresh?: () => void;
};

function assignmentOf(record: Record<string, unknown> | null | undefined): TaskAssignment | null {
  return (record?.assignment as TaskAssignment | null) ?? null;
}

export function TaskAssignmentControl({
  runId,
  taskCode,
  taskRevision = 0,
  assignment = null,
  members = [],
  actorBotId,
  actorIsLeader = false,
  runStatus = "",
  staticReadOnly = false,
  readOnly = false,
  compact = false,
  showNote = false,
  showError = true,
  showPermissionHint = false,
  hideLabel = false,
  className,
  onNotice,
  onAssigned,
  onTasksRefresh,
  onRefresh,
}: TaskAssignmentControlProps) {
  const [current, setCurrent] = useState<{ assignment: TaskAssignment | null; revision: number }>({
    assignment,
    revision: taskRevision,
  });
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState(false);
  // Late responses from a previous run/task must never overwrite the new selection.
  const scopeRef = useRef(0);

  useEffect(() => {
    scopeRef.current += 1;
    setNotice("");
    setPending(false);
  }, [runId, taskCode]);

  useEffect(() => {
    // Server data wins whenever the caller refreshes it.
    setCurrent({ assignment, revision: taskRevision });
  }, [assignment, taskRevision]);

  const runReadOnly = READ_ONLY_RUN_STATES.has(runStatus);
  const canWrite =
    Boolean(actorIsLeader && actorBotId && runId) && !runReadOnly && !staticReadOnly && !readOnly;
  const readOnlyNote = staticReadOnly
    ? "静态演示项目为只读快照，不支持修改。"
    : runReadOnly
      ? "运行已结束，派发记录只读。"
      : readOnly
        ? "该运行只读，不支持修改派发。"
        : "";

  function report(message: string) {
    setNotice(message);
    onNotice?.(message);
  }

  async function submit(value: string) {
    if (!canWrite || !runId || !actorBotId) return;
    const scope = scopeRef.current;
    setPending(true);
    setNotice("");
    onNotice?.("");
    try {
      const updated = await api.assignTask(
        runId,
        taskCode,
        { assignee_bot_id: value || null, expected_revision: Number(current.revision ?? 0) },
        actorBotId,
      );
      if (scope !== scopeRef.current) return;
      const record = (updated || {}) as Record<string, unknown>;
      const nextAssignment = assignmentOf(record);
      const nextRevision =
        typeof record.revision === "number" ? record.revision : Number(current.revision ?? 0) + 1;
      setCurrent({ assignment: nextAssignment, revision: nextRevision });
      onAssigned?.(nextAssignment, nextRevision);
      onRefresh?.();
      if (!nextAssignment) report("已清除派发；该任务仍按角色自动调度。");
    } catch (err) {
      if (scope !== scopeRef.current) return;
      if (err instanceof ApiError && err.status === 409 && err.category === "revision_conflict") {
        report("派发冲突：该任务已被更新，已刷新服务器派发，请重试。");
        // Refresh only the server-owned overlay/revision; never report a failed
        // write as a success.
        try {
          const fresh = await api.tasks(runId);
          if (scope !== scopeRef.current) return;
          const freshRows = Array.isArray(fresh) ? fresh : [];
          onTasksRefresh?.(freshRows);
          const server = freshRows.find((item: any) => String(item?.code) === taskCode);
          if (server) {
            const serverAssignment = (server.assignment as TaskAssignment | null) ?? null;
            const serverRevision =
              typeof server.revision === "number" ? server.revision : Number(current.revision ?? 0);
            setCurrent({ assignment: serverAssignment, revision: serverRevision });
            onAssigned?.(serverAssignment, serverRevision);
          }
        } catch {
          // The conflict notice stays; the next poll retries the read.
        }
      } else if (err instanceof ApiError && err.status === 409 && err.category === "run_busy") {
        report("运行正忙：执行批次占用写锁，请稍后重试派发。");
      } else {
        report(err instanceof Error ? err.message : "派发失败，请重试。");
      }
    } finally {
      if (scope === scopeRef.current) setPending(false);
    }
  }

  const visibleNotice = showError ? notice : "";

  return (
    <div
      className={["task-assignment", compact ? "is-compact" : "", className].filter(Boolean).join(" ")}
      data-testid={`assignment-control-${taskCode}`}
    >
      {!hideLabel && (
        <label className="task-assignment-label" htmlFor={`assignment-select-${taskCode}`}>
          派发给
        </label>
      )}
      <select
        id={`assignment-select-${taskCode}`}
        data-testid={`assignment-select-${taskCode}`}
        aria-label={`派发 ${taskCode}`}
        value={current.assignment?.assignee_bot_id ?? ""}
        disabled={!canWrite || pending}
        onChange={(event) => void submit(event.target.value)}
      >
        <option value="">自动派发（待调度）</option>
        {members.map((member) => (
          <option key={member.bot_id} value={member.bot_id}>
            {member.display_name}
            {member.is_leader ? "（Leader）" : ""}
          </option>
        ))}
      </select>
      {current.assignment?.source === "auto" && (
        <span className="assignment-source" data-testid={`assignment-source-${taskCode}`} title="按角色自动派发">自动</span>
      )}
      <span className="muted assignment-assignee-name" data-testid={`assignment-assignee-${taskCode}`}>
        {current.assignment ? `${current.assignment.assignee_display_name}${current.assignment.source === "auto" ? " · 自动派发" : ""}` : compact ? "尚未派发" : "尚未派发（调度时自动指定 Bot）"}
      </span>
      {readOnlyNote && (
        <span className="task-assignment-readonly" data-testid="assignment-readonly-note">
          {readOnlyNote}
        </span>
      )}
      {showPermissionHint && !canWrite && !readOnlyNote && (
        <span className="task-assignment-readonly" data-testid="assignment-permission-note">
          只读：仅有项目 Leader 可以修改派发。
        </span>
      )}
      {visibleNotice && (
        <div className="well assignment-error" role="alert" data-testid="assignment-error">
          {visibleNotice}
        </div>
      )}
      {showNote && (
        <details className="assignment-help reading-details">
          <summary>派发说明</summary>
          <p className="assignment-note" data-testid="assignment-semantics-note">
            {compact ? ASSIGNMENT_SEMANTICS_NOTE_COMPACT : ASSIGNMENT_SEMANTICS_NOTE}
          </p>
        </details>
      )}
    </div>
  );
}

export default TaskAssignmentControl;
