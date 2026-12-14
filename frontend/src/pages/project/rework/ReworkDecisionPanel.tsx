import { useEffect, useState } from "react";
import type { ReworkPreviewResponse, ReworkProblem, ReworkRoutePlan } from "../../../api/types";
import { decisionEnabled, executeEnabled, PROBLEM_STATE_LABELS, ROUTE_LABELS } from "./reworkProjection";
import "./reworkDecision.css";

export function agentRevisionReason(preview: ReworkPreviewResponse | undefined): string {
  if (!preview?.plan) return "";
  if (preview.plan.route === "plan_rework") {
    const revision = (preview.plan_changes || []).filter(item => item.field_changes?.length && item.reason?.trim())
      .map(item => `${item.task_code}：${item.reason.trim()}`).join("\n\n");
    if (revision) return revision;
  }
  // A re-diagnosis may change the route while retaining historical PLAN changes.
  // Only the current diagnosis and route can justify the current approval.
  const facts = preview.diagnosis?.facts?.filter(item => item.trim()) || [];
  const unknowns = preview.diagnosis?.unknowns?.filter(item => item.trim()) || [];
  return [...new Set([
    preview.plan.reason?.trim(),
    facts.length ? `诊断事实：\n${facts.join("\n")}` : "",
    preview.problem?.detail?.trim() || preview.problem?.title?.trim(),
    unknowns.length ? `待确认事项：\n${unknowns.join("\n")}` : "",
  ].filter(Boolean))].join("\n\n");
}

export type ReworkDecisionPanelProps = {
  problem: ReworkProblem;
  plan?: ReworkRoutePlan | null;
  actorKind?: "human" | "bot";
  busy?: boolean;
  error?: string | null;
  revisionReason?: string;
  generationRequest?: ReworkPreviewResponse["generation_request"];
  onDecide?: (action: "approve" | "reject" | "defer" | "request_evidence", reason: string) => void;
  onExecute?: () => void;
  onRefresh?: () => void;
};

export function ReworkDecisionPanel({
  problem,
  plan,
  actorKind = "human",
  busy = false,
  error = null,
  revisionReason = "",
  generationRequest,
  onDecide,
  onExecute,
  onRefresh,
}: ReworkDecisionPanelProps) {
  const [reason, setReason] = useState("");
  useEffect(() => setReason(""), [problem.problem_id, problem.revision, plan?.route]);
  const planRework = plan?.route === "plan_rework";
  const autoReason = revisionReason.trim() || [plan?.reason?.trim(), problem.detail?.trim() || problem.title?.trim()].filter(Boolean).join("\n\n");
  const reasonLabel = planRework ? "Agent 修订理由" : "当前诊断与处理依据";
  const queued = planRework && ["waiting", "running"].includes(generationRequest?.status || "");
  const canDecide = decisionEnabled(problem, actorKind) && !busy && !queued;
  const canExecute = executeEnabled(problem, actorKind) && !busy && !planRework;
  const approved = problem.workflow_state === "planned" && Boolean(problem.latest_decision_id);
  const processing = ["fixing", "reverifying"].includes(problem.workflow_state);
  const approvalLabel = busy ? "正在提交…" : queued ? "等待本批结束后生成候选"
    : approved ? (planRework ? "候选生成决策已保存" : "路线已批准")
    : processing ? "无需重复批准" : planRework ? "生成修订计划候选" : "批准路线";
  const approveDisabled = !canDecide || approved || !plan || (!autoReason && !reason.trim());
  return (
    <section className="rework-decision" data-testid="rework-decision" aria-label="返工决策">
      <header className="rework-decision-head">
        <div>
          <h3>决策</h3>
          {plan && (
            <p className="rework-decision-route" data-testid="rework-proposed-route">
              依据 {plan.rule_id}：{ROUTE_LABELS[plan.route] || plan.route}
              {plan.auto_executable ? "（满足自动执行条件）" : "（需人工批准）"}
            </p>
          )}
        </div>
        <span className="rework-decision-rev">rev {problem.revision}</span>
      </header>
      {error && (
        <p className="rework-decision-error" role="alert" data-testid="rework-decision-error">
          {error}
          {onRefresh && (
            <button type="button" className="rework-decision-secondary" onClick={onRefresh}>
              刷新状态
            </button>
          )}
        </p>
      )}
      {approved && (
        <div className="rework-decision-status is-ok" role="status" data-testid="rework-approved-status">
          <strong>{planRework ? "候选生成决策已保存" : "路线已批准"}</strong>
          <p>
            {planRework
              ? "请审查计划差异并批准新计划，随后单独确认恢复执行。"
              : "批准结果已保存。请确认后点击“开始修复”；批准本身不会启动任务。"}
          </p>
        </div>
      )}
      {processing && (
        <div className="rework-decision-status" role="status" data-testid="rework-processing-status">
          <strong>{`此问题已进入${PROBLEM_STATE_LABELS[problem.workflow_state]}流程，无需重复批准`}</strong>
          <p>这是该问题的处理记录。若任务再次受阻，请处理该任务最新的问题；当前是否运行请以执行面板为准。</p>
        </div>
      )}
      {autoReason && (
        <div className="rework-decision-reason" data-testid="agent-revision-reason">
          <strong>{reasonLabel}（已自动带入）</strong>
          <p>{autoReason}</p>
        </div>
      )}
      {planRework && generationRequest && generationRequest.status !== "succeeded" && (
        <div
          className="rework-decision-status"
          role={generationRequest.status === "failed" ? "alert" : "status"}
          data-testid="rework-generation-status"
        >
          <strong>{queued ? "候选生成请求已登记" : "候选未生成"}</strong>
          <p>{generationRequest.message}</p>
          {queued && <p>可以关闭窗口，稍后重新打开查看；无需重复点击或刷新，生成后仍需人工批准。</p>}
        </div>
      )}
      <label htmlFor="rework-reason" className="rework-decision-note-label">
        人工备注（选填）
      </label>
      <textarea
        id="rework-reason"
        className="rework-decision-note"
        data-testid="rework-reason"
        value={reason}
        onChange={(event) => setReason(event.target.value)}
        rows={2}
        disabled={busy}
        placeholder="批准时自动带入当前处理依据；有补充意见再填写"
      />
      <div className="rework-decision-actions">
        <button
          type="button"
          className="rework-decision-secondary"
          disabled={!canDecide || !reason.trim()}
          onClick={() => onDecide?.("request_evidence", reason)}
        >
          补证据
        </button>
        <button
          type="button"
          className="rework-decision-secondary"
          disabled={!canDecide || !reason.trim()}
          onClick={() => onDecide?.("defer", reason)}
        >
          暂缓
        </button>
        <button
          type="button"
          className="rework-decision-danger"
          disabled={!canDecide || !reason.trim()}
          onClick={() => onDecide?.("reject", reason)}
        >
          拒绝
        </button>
        <button
          type="button"
          className={canExecute ? "rework-decision-primary" : "rework-decision-secondary"}
          data-testid="rework-execute"
          disabled={!canExecute}
          onClick={() => onExecute?.()}
        >
          开始修复
        </button>
        <button
          type="button"
          className="rework-decision-primary"
          aria-label={approvalLabel}
          disabled={approveDisabled}
          onClick={() => onDecide?.("approve", autoReason
            ? `${reasonLabel}：\n${autoReason}${reason.trim() ? `\n\n人工备注：\n${reason.trim()}` : ""}`
            : reason)}
        >
          {approvalLabel}
        </button>
      </div>
      <p className="rework-decision-hint">{planRework ? "生成候选后仍需审查差异并人工批准。" : "批准路线后仍需单独确认开始修复，不会自动启动任务。"}补证据、暂缓或拒绝时，请在备注中说明处理意见。</p>
      {actorKind !== "human" && <p className="rework-decision-hint">Bot 只能报告、诊断和复验，不能批准基线或启动执行。</p>}
    </section>
  );
}

export default ReworkDecisionPanel;
