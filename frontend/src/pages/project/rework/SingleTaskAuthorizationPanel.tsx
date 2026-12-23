import { useEffect, useState } from "react";
import type { ReworkProblem, SingleTaskAuthorization } from "../../../api/types";

export type SingleTaskAuthorizationPayload = {
  confirm_single_task_execution: boolean;
  expected_revision: number;
  plan_hash: string;
  problem_id: string;
  task_code: string;
  purpose: "task_repair";
  task_budget_limit: number;
  expires_seconds: number;
  reason: string;
};

export type SingleTaskAuthorizationPanelProps = {
  problem: ReworkProblem;
  authorizations?: SingleTaskAuthorization[];
  planHash: string;
  actorKind?: "human" | "bot";
  busy?: boolean;
  error?: string | null;
  onApprove?: (body: SingleTaskAuthorizationPayload) => void;
  onStart?: (authorizationId: string) => void;
  onRevoke?: (authorizationId: string) => void;
};

function defaultTaskCode(problem: ReworkProblem): string {
  if (problem.task_code) return problem.task_code;
  const target = (problem.route_plan?.target_refs || []).find((ref) => ref.kind === "task");
  return target?.id || "";
}

function budgetText(auth: SingleTaskAuthorization): string {
  const budget = auth.budget;
  const limit = budget?.effective_limit ?? auth.approval_effective_limit ?? auth.task_budget_limit;
  const remaining = budget?.remaining ?? auth.approval_remaining ?? 0;
  const used = budget?.used ?? Math.max(limit - remaining, 0);
  return `累计上限 ${Number(limit).toLocaleString()} · 已用 ${Number(used).toLocaleString()} · 本次授权剩余 ${Number(remaining).toLocaleString()} tokens`;
}

const STATUS_LABELS: Record<string, string> = {
  approved: "已批准（未启动）",
  active: "执行中",
  consumed: "已使用",
  failed: "启动失败",
  revoked: "已撤销",
  expired: "已过期",
  persistence_failed: "未保存",
  cancelled: "已取消",
};

export function SingleTaskAuthorizationPanel({
  problem,
  authorizations = [],
  planHash,
  actorKind = "human",
  busy = false,
  error = null,
  onApprove,
  onStart,
  onRevoke,
}: SingleTaskAuthorizationPanelProps) {
  const target = defaultTaskCode(problem);
  const [taskCode, setTaskCode] = useState(target);
  const [budgetLimit, setBudgetLimit] = useState("");
  const [expiresSeconds, setExpiresSeconds] = useState("900");
  const [reason, setReason] = useState("");
  const [confirm, setConfirm] = useState(false);
  useEffect(() => {
    setTaskCode(defaultTaskCode(problem));
    setBudgetLimit("");
    setExpiresSeconds("900");
    setReason("");
    setConfirm(false);
  }, [problem.problem_id, problem.revision]);
  const numericBudget = Number(budgetLimit);
  const numericExpiry = Number(expiresSeconds);
  const canApprove = actorKind === "human" && !busy && confirm
    && Boolean(taskCode.trim()) && Number.isInteger(numericBudget) && numericBudget > 0
    && Number.isInteger(numericExpiry) && numericExpiry > 0 && numericExpiry <= 3600;
  const latestApproved = authorizations.find((item) => item.status === "approved");
  const canStart = actorKind === "human" && !busy && Boolean(latestApproved);
  return (
    <section className="well" data-testid="single-task-authorization" style={{ padding: 10, marginBottom: 10 }}>
      <div className="hint" style={{ fontWeight: 600 }}>单任务执行授权（审批与启动分离）</div>
      <p className="hint" style={{ margin: "4px 0" }}>
        仅授权当前问题指定的一个任务执行一次编码尝试；不会批准整次运行恢复，也不会派发其他任务。
        一次编码尝试内允许正常多轮模型请求和独立评审，失败后不会自动二次编码。
      </p>
      {authorizations.length > 0 && (
        <ul style={{ margin: "6px 0", paddingLeft: 18 }} data-testid="single-task-authorizations">
          {authorizations.map((auth) => (
            <li key={auth.authorization_id} data-testid={`single-task-authorization-${auth.authorization_id}`}>
              <div>
                <strong>{auth.task_code}</strong> · {STATUS_LABELS[auth.status] || auth.status}
                {' '}· 审批人 {auth.operator}
              </div>
              <div className="hint" data-testid="single-task-budget">{budgetText(auth)}</div>
              <div className="hint">
                到期：{new Date(auth.expires_at * 1000).toLocaleString()}
                {auth.execution_id ? ` · 执行 ${auth.execution_id}` : ""}
                {auth.outcome ? ` · 结果 ${auth.outcome}` : ""}
                {auth.error ? ` · ${auth.error}` : ""}
              </div>
              <div style={{ display: "flex", gap: 6, marginTop: 4 }}>
                {auth.status === "approved" && actorKind === "human" && (
                  <button type="button" className="chip" data-testid="single-task-start"
                    disabled={busy || !canStart} onClick={() => onStart?.(auth.authorization_id)}>
                    开始单任务执行（一次编码）
                  </button>
                )}
                {["approved", "active"].includes(auth.status) && actorKind === "human" && onRevoke && (
                  <button type="button" className="chip" data-testid="single-task-revoke"
                    disabled={busy} onClick={() => onRevoke(auth.authorization_id)}>
                    撤销授权
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      {(
        <div style={{ display: "grid", gap: 6, marginTop: 6 }}>
          <label htmlFor="single-task-code" className="hint">目标任务（唯一）</label>
          <input id="single-task-code" data-testid="single-task-task-code" value={taskCode}
            disabled={busy || actorKind !== "human"} onChange={(event) => setTaskCode(event.target.value)} />
          <label htmlFor="single-task-budget-limit" className="hint">本次授权累计 token 上限（含已用量，历史追加不得突破）</label>
          <input id="single-task-budget-limit" data-testid="single-task-budget-limit" type="number" min={1}
            placeholder="例如 1500000" value={budgetLimit} disabled={busy}
            onChange={(event) => setBudgetLimit(event.target.value)} />
          <label htmlFor="single-task-expiry" className="hint">授权有效秒数（1–3600）</label>
          <input id="single-task-expiry" data-testid="single-task-expiry" type="number" min={1} max={3600}
            value={expiresSeconds} disabled={busy} onChange={(event) => setExpiresSeconds(event.target.value)} />
          <label htmlFor="single-task-reason" className="hint">批准理由（必填）</label>
          <input id="single-task-reason" data-testid="single-task-reason" value={reason}
            disabled={busy || actorKind !== "human"} onChange={(event) => setReason(event.target.value)} />
          <label className="hint" style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <input type="checkbox" data-testid="single-task-confirm" checked={confirm}
              disabled={busy || actorKind !== "human"} onChange={(event) => setConfirm(event.target.checked)} />
            我确认只授权上述唯一任务执行一次编码尝试，严格受此累计预算和到期时间约束
          </label>
          <div>
            <button type="button" className="rework-decision-primary" data-testid="single-task-approve"
              disabled={!canApprove || !reason.trim() || actorKind !== "human"}
              onClick={() => onApprove?.({
                confirm_single_task_execution: true,
                expected_revision: problem.revision,
                plan_hash: planHash,
                problem_id: problem.problem_id,
                task_code: taskCode.trim(),
                purpose: "task_repair",
                task_budget_limit: numericBudget,
                expires_seconds: numericExpiry,
                reason: reason.trim(),
              })}>
              {busy ? "正在提交…" : "批准单任务执行授权（不启动）"}
            </button>
          </div>
        </div>
      )}
      {error && <p role="alert" className="hint" style={{ color: "#b42318" }}>{error}</p>}
    </section>
  );
}

export default SingleTaskAuthorizationPanel;
