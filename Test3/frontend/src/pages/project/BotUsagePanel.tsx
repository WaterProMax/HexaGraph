import { BotAvatar } from "../../components/BotAvatar";
import type { MonitorTask } from "../../api/types";
import type { AssignmentBoardTask } from "./TaskAssignmentBoard";
import type { TeamMember } from "./TeamStrip";
import { buildBotUsage } from "./botUsage";
import { formatDuration, formatNumber } from "./runMonitor";

type Props = {
  tasks: AssignmentBoardTask[];
  members: TeamMember[];
  metrics?: MonitorTask[];
  loading?: boolean;
  error?: string;
  staticReadOnly?: boolean;
  onLocateTask?: (code: string) => void;
  onRefresh?: () => void;
};

export function BotUsagePanel({ tasks, members, metrics, loading, error, staticReadOnly, onLocateTask, onRefresh }: Props) {
  const groups = buildBotUsage(tasks, members, metrics);
  const measured = groups.reduce((sum, group) => sum + group.measured, 0);
  const tokens = groups.reduce((sum, group) => sum + (group.tokens ?? 0), 0);
  return (
    <aside className="bot-usage-panel" aria-label="Bot 用量记录" data-testid="bot-usage-panel">
      <div className="usage-panel-heading">
        <div><span className="liquid-eyebrow">TEAM ACTIVITY</span><h2>Bot 用量记录</h2></div>
        <span className="usage-live" data-state={error ? "error" : loading ? "loading" : "ready"}>{staticReadOnly ? "静态快照" : error ? "更新失败" : loading ? "加载中" : "每 2 秒更新"}</span>
      </div>
      <div className="usage-overview">
        <div><span>任务 Token</span><strong>{measured ? formatNumber(tokens) : "—"}</strong></div>
        <div><span>已记录任务</span><strong>{measured}<small> / {tasks.length}</small></strong></div>
      </div>
      <p className="usage-explanation">按当前派发汇总任务用量，非 Bot 独立账单。耗时为最近完成轮次，未记录时显示 —。</p>
      {loading && !metrics && <p role="status">正在加载执行记录…</p>}
      {error && <div className="usage-error" role="alert"><span>{metrics ? "更新失败，保留上次记录。" : "暂时无法加载用量记录。"}</span><button type="button" className="chip" onClick={onRefresh}>重试</button></div>}
      {!groups.length && <p className="usage-empty">邀请 Bot 并生成任务后，用量记录会显示在这里。</p>}
      <div className="usage-bots">
        {groups.map((group) => (
          <details className="usage-bot" key={group.id} data-testid={`bot-usage-${group.id}`}>
            <summary>
              <div className="usage-bot-identity">
                {group.member ? <BotAvatar bot={group.member} size={32} /> : <span className="usage-unassigned" aria-hidden>↗</span>}
                <div><strong>{group.name}</strong><span>{group.records.length} 项任务 · {group.records.filter(({ task, metric }) => !task.needsReconciliation && !metric?.needs_reconciliation && (task.status === "done" || task.status === "completed")).length} 已完成</span></div>
                <span className="usage-chevron" aria-hidden>⌄</span>
              </div>
              <div className="usage-bot-totals">
                <span><b>{formatNumber(group.tokens)}</b> Token</span>
                <span title={`${group.timed} / ${group.records.length} 项任务有完成耗时记录`}><b>{formatDuration(group.seconds)}</b> 已记录耗时</span>
              </div>
            </summary>
            <div className="usage-records">
              {!group.records.length && <p className="usage-empty">尚未派发任务</p>}
              {group.records.map(({ task, metric }) => (
                <div className="usage-record" key={task.code} data-testid={`usage-record-${task.code}`}>
                  <div className="usage-record-head">
                    <button type="button" disabled={!onLocateTask} onClick={() => onLocateTask?.(task.code)} title={task.title}>{task.code} · {task.title}</button>
                    <span className={`usage-state status-${task.needsReconciliation || metric?.needs_reconciliation ? "blocked" : metric?.status || task.status}`}>{task.needsReconciliation || metric?.needs_reconciliation ? "待核查" : metric?.state || task.status}</span>
                  </div>
                  <div className="usage-record-metrics"><span>{formatNumber(metric?.tokens_used)} Token</span><span>{formatDuration(metric?.duration_seconds)}</span><span>{metric ? `${metric.execution_step_count} 步 · ${metric.repair_rounds} 轮修复` : "等待记录"}</span></div>
                </div>
              ))}
            </div>
          </details>
        ))}
      </div>
    </aside>
  );
}
