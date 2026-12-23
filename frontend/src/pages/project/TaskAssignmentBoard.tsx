import { useEffect, useState } from "react";
import { ArrowLeftOutlined } from "@ant-design/icons";
import type { MonitorTask, TaskAssignment } from "../../api/types";
import { TeamStrip, type TeamMember } from "./TeamStrip";
import { TaskAssignmentControl, ASSIGNMENT_SEMANTICS_NOTE } from "./TaskAssignmentControl";
import { BotUsagePanel } from "./BotUsagePanel";

/**
 * A2/A3: the classroom dispatch board, now the 派发 view of the run
 * workbench (`/projects/:id` → 开发任务 → `/workstation/:runId` → 派发).
 *
 * The Leader picks which project member is responsible for each task block.
 * This is an annotation overlay only: execution and role memory stay
 * role-scoped (coder/tester), the scheduler is unchanged, and an unassigned
 * task still runs by role.  The group chat reuses the existing project
 * discussion — this board never creates a second chat.
 */

export type AssignmentBoardTask = {
  code: string;
  title: string;
  role?: string;
  dependsOn?: string[];
  status: string;
  revision?: number;
  assignment?: TaskAssignment | null;
  needsReconciliation?: boolean;
};

export type TaskAssignmentBoardProps = {
  runId?: string;
  tasks: AssignmentBoardTask[];
  members?: TeamMember[];
  actorBotId?: string;
  /** Defaults to false: an unknown actor never gets write controls. */
  actorIsLeader?: boolean;
  /** Run status from the run view; done/terminated makes the board read-only. */
  runStatus?: string;
  /** Static snapshot project: disable before any PUT, never rely on the 409. */
  staticReadOnly?: boolean;
  onRefresh?: () => void;
  onLocateTask?: (code: string) => void;
  onShowDiscussion?: () => void;
  onInvite?: () => void;
  onManage?: () => void;
  /** Controlled selection for the classroom grid; the board itself stays internal otherwise. */
  selected?: string;
  onSelect?: (code: string) => void;
  /** Dense rows for the classroom grid; interactions are unchanged. */
  compact?: boolean;
  usageTasks?: MonitorTask[];
  usageLoading?: boolean;
  usageError?: string;
  onUsageRefresh?: () => void;
};

const READ_ONLY_RUN_STATES = new Set(["done", "terminated"]);

export function TaskAssignmentBoard({
  runId,
  tasks,
  members = [],
  actorBotId,
  actorIsLeader = false,
  runStatus = "",
  staticReadOnly = false,
  onRefresh,
  onLocateTask,
  onShowDiscussion,
  onInvite,
  onManage,
  selected,
  onSelect,
  compact = false,
  usageTasks,
  usageLoading,
  usageError,
  onUsageRefresh,
}: TaskAssignmentBoardProps) {
  const [rows, setRows] = useState<AssignmentBoardTask[]>(tasks);
  const [notice, setNotice] = useState("");
  const [search, setSearch] = useState("");
  useEffect(() => {
    setRows(tasks);
    setNotice("");
  }, [runId, tasks]);

  const runReadOnly = READ_ONLY_RUN_STATES.has(runStatus);
  const leader = members.find((member) => member.is_leader);
  const teamReady = members.length >= 2 && Boolean(leader);
  const unassigned = rows.filter((row) => !row.assignment).length;
  const visibleRows = rows.filter((row) => `${row.code} ${row.title} ${row.role || ""} ${row.assignment?.assignee_display_name || ""}`.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  const usageByCode = new Map((usageTasks || []).map((task) => [task.code, task]));

  function applyAssignment(task: AssignmentBoardTask, assignment: TaskAssignment | null, revision: number) {
    setRows((current) => current.map((row) => (row.code === task.code ? { ...row, assignment, revision } : row)));
  }

  /** A 409 refresh returns the whole run's tasks; update every row, not only the edited one. */
  function applyServerRows(serverRows: unknown[]) {
    setRows((current) =>
      current.map((row) => {
        const server = (serverRows as any[]).find((item) => String(item?.code) === row.code);
        if (!server) return row;
        return {
          ...row,
          assignment: (server.assignment as TaskAssignment | null) ?? null,
          revision: typeof server.revision === "number" ? server.revision : row.revision,
        };
      }),
    );
  }

  const teamHeader = (
    <>
      <div className="assignment-team" data-testid="assignment-team">
        <TeamStrip members={members} onInvite={onInvite || (() => {})} onManage={onManage || (() => {})} showActions={false} />
        <span className="chip" data-testid="assignment-leader">
          {leader ? `Leader：${leader.display_name}` : "尚未设置 Leader"}
        </span>
        <span className="muted" data-testid="assignment-member-names">
          {members.length > 0 ? members.map((member) => member.display_name).join("、") : "暂无成员"}
        </span>
        {onShowDiscussion && (
          <button type="button" className="assignment-back-to-discussion" data-testid="assignment-back-to-discussion" onClick={onShowDiscussion}>
            <ArrowLeftOutlined aria-hidden="true" />
            <span>回到项目讨论</span>
          </button>
        )}
      </div>
      {!teamReady && (
        <div className="well" data-testid="assignment-team-guidance" style={{ padding: "10px 12px", marginBottom: 10 }}>
          <span>先邀请 Bot：项目至少需要 2 名成员并设置 Leader，才能开始讨论。</span>
          {onInvite && (
            <button type="button" className="chip primary" data-testid="assignment-invite" style={{ marginLeft: 8 }} onClick={onInvite}>
              邀请更多 Bot
            </button>
          )}
          {onManage && (
            <button type="button" className="chip" data-testid="assignment-manage" style={{ marginLeft: 8 }} onClick={onManage}>
              管理项目成员
            </button>
          )}
        </div>
      )}
    </>
  );

  if (!runId || rows.length === 0) {
    return (
      <div data-testid="assignment-board" className={`assignment-board${compact ? " is-compact" : ""}`}>
        <div className="assignment-head">
          <h2 className="assignment-title">任务派发</h2>
        </div>
        {teamHeader}
        <div className="well muted assignment-empty" data-testid="assignment-empty">
          确认需求规格并完成设计规格确认后，才会出现可划分的任务。
        </div>
      </div>
    );
  }

  return (
    <div data-testid="assignment-board" className={`assignment-board${compact ? " is-compact" : ""}`}>
      <div className="assignment-head">
        <h2 className="assignment-title">任务派发</h2>
        <span className="assignment-count" data-testid="assignment-unassigned-count">
          还有 {unassigned} 项未指定负责人{compact ? "" : "（调度时自动派发）"}
        </span>
      </div>
      <div className="assignment-workspace">
      <div className="assignment-body">
        {teamHeader}
        <details className="assignment-help reading-details">
          <summary>派发规则与角色分工</summary>
          <p className="assignment-note" data-testid="assignment-semantics-note">
            {ASSIGNMENT_SEMANTICS_NOTE}
          </p>
        </details>
        {notice && (
          <div className="well assignment-error" role="alert" data-testid="assignment-error">
            {notice}
          </div>
        )}
        {runReadOnly && <p className="assignment-note">运行已结束，派发记录只读。</p>}
        {staticReadOnly && <p className="assignment-note">静态演示项目：派发和执行记录只读。</p>}
        <div className="assignment-list-toolbar">
          <label className="assignment-search"><span aria-hidden>⌕</span><input aria-label="搜索派发任务" placeholder="搜索任务、角色或 Bot…" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
          <span>{visibleRows.length} 项任务</span>
        </div>
        <div className="assignment-table-scroll" role="region" aria-label="任务派发表" tabIndex={0}>
        <table className="assignment-table">
        <thead>
          <tr>
            <th>{compact ? "编号" : "任务代码"}</th>
            <th>标题</th>
            <th title="角色决定执行槽位与记忆主语">角色</th>
            <th>依赖</th>
            <th title="派发对象（项目成员）">派发对象</th>
            <th>状态</th>
            <th>用量记录</th>
          </tr>
        </thead>
        <tbody>
          {visibleRows.map((row) => (
            <tr
              key={row.code}
              data-testid={`assignment-row-${row.code}`}
              data-selected={selected === row.code ? "true" : undefined}
              className={selected === row.code ? "is-selected" : undefined}
              onClick={(event) => {
                // In the classroom grid a row click only moves the shared selection;
                // controls inside the row keep their own behaviour.
                if ((event.target as HTMLElement).closest("select, button, a, input, textarea")) return;
                onSelect?.(row.code);
              }}
            >
              <td className="mono">
                {onSelect || onLocateTask ? (
                  <button
                    type="button"
                    className="chip"
                    onClick={() => (onSelect ?? onLocateTask)!(row.code)}
                  >
                    {row.code}
                  </button>
                ) : (
                  row.code
                )}
              </td>
              <td>{row.title}</td>
              <td>{row.role || "未标注"}</td>
              <td className="mono">{(row.dependsOn || []).join("、") || "—"}</td>
              <td>
                <TaskAssignmentControl
                  runId={runId}
                  taskCode={row.code}
                  taskRevision={row.revision}
                  assignment={row.assignment}
                  members={members}
                  actorBotId={actorBotId}
                  actorIsLeader={actorIsLeader}
                  runStatus={runStatus}
                  staticReadOnly={staticReadOnly}
                  hideLabel
                  showError={false}
                  onNotice={setNotice}
                  onAssigned={(assignment, revision) => applyAssignment(row, assignment, revision)}
                  onTasksRefresh={applyServerRows}
                  onRefresh={onRefresh}
                />
              </td>
              <td>
                <span className={`chip status-${row.needsReconciliation ? "blocked" : row.status}`}>{row.needsReconciliation ? "待核查" : row.status}</span>
              </td>
              <td className="assignment-usage-cell">
                <strong>{usageByCode.has(row.code) ? `${usageByCode.get(row.code)!.tokens_used.toLocaleString("zh-CN")} Token` : "—"}</strong>
                <span>{usageByCode.get(row.code)?.duration_seconds != null ? `${usageByCode.get(row.code)!.duration_seconds}s` : "耗时未记录"}</span>
              </td>
            </tr>
          ))}
          </tbody>
        </table>
        {!visibleRows.length && <p className="assignment-empty" role="status">没有匹配的任务，试试其他关键词。</p>}
        </div>
      </div>
      <BotUsagePanel tasks={rows} members={members} metrics={usageTasks} loading={usageLoading} error={usageError} staticReadOnly={staticReadOnly} onLocateTask={onLocateTask} onRefresh={onUsageRefresh} />
      </div>
    </div>
  );
}

export default TaskAssignmentBoard;
