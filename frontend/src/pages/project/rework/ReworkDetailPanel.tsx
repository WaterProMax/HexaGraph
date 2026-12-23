import type { ReactNode } from "react";
import type { ReverifyAuthorizationScope, ReworkDetailResponse, ReworkProblem } from "../../../api/types";
import { PROBLEM_STATE_LABELS } from "./reworkProjection";
import { SingleTaskAuthorizationPanel, type SingleTaskAuthorizationPayload } from "./SingleTaskAuthorizationPanel";

type DetailData = Partial<ReworkDetailResponse>;

export type ReworkDetailPanelProps = {
  problem: ReworkProblem;
  detail?: DetailData;
  onLocateTask?: (code: string) => void;
  onReconcile?: (decision: "mark_failed" | "mark_succeeded") => void;
  verifying?: boolean;
  authorizationRequired?: boolean;
  error?: string | null;
  authorizationScope?: ReverifyAuthorizationScope | null;
  hasAdoptedPlan?: boolean;
  onVerify?: () => void;
  onRetryVerification?: () => void;
  onRequestAuthorization?: () => void;
  onConfirmReverifyAuthorization?: (scope: ReverifyAuthorizationScope) => void;
  onApproveSingleTask?: (body: SingleTaskAuthorizationPayload) => void;
  onStartSingleTask?: (authorizationId: string) => void;
  onRevokeSingleTask?: (authorizationId: string) => void;
  planHash?: string;
  onRefresh?: () => void;
};

function verificationView({
  problem,
  latestExecutionStatus,
  latestVerificationResult,
  verifying,
  authorizationRequired,
  hasAdoptedPlan,
}: {
  problem: ReworkProblem;
  latestExecutionStatus?: string;
  latestVerificationResult?: string;
  verifying: boolean;
  authorizationRequired: boolean;
  hasAdoptedPlan: boolean;
}) {
  if (problem.workflow_state === "resolved") {
    return { key: "passed", label: "复验通过，已解除阻塞", detail: "独立验收记录已通过，当前问题的阻塞已释放。" };
  }
  if (authorizationRequired) {
    return { key: "auth", label: "等待授权", detail: "当前执行授权缺失、过期或范围不覆盖该问题；重新确认授权后再复验。" };
  }
  if (verifying || problem.workflow_state === "reverifying" || latestVerificationResult === "passed") {
    return { key: "running", label: "正在复验", detail: "后端正在当前集成候选上执行独立验收，请勿重复提交。" };
  }
  if (latestVerificationResult === "failed") {
    return { key: "failed", label: "复验未通过", detail: "独立验收失败，阻塞仍然有效；可核对证据后重试复验。" };
  }
  if (latestExecutionStatus === "succeeded") {
    return { key: "pending", label: "修复已完成，等待独立复验", detail: "修复执行成功不等于验收通过；需在当前集成候选上运行独立检查。" };
  }
  if (problem.kind === "plan_gap" && hasAdoptedPlan && ["fixing", "reverifying"].includes(problem.workflow_state)) {
    return { key: "pending", label: "修复计划已采用，等待独立复验", detail: "已采用任务计划修订；需在当前候选上独立复验并重新执行受影响任务。" };
  }
  if (latestExecutionStatus === "failed") {
    return { key: "failed", label: "修复执行失败", detail: "修复尝试未成功，请查看执行记录后处理。" };
  }
  if (latestExecutionStatus === "unknown") {
    return { key: "unknown", label: "执行结果未知，等待核对", detail: "不会自动重放；请核对后标记失败或成功。" };
  }
  return { key: "idle", label: "等待修复执行", detail: "需要先完成已批准的修复执行，再独立复验。" };
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rework-detail-section" data-testid={`rework-section-${title}`} style={{ marginBottom: 10 }}>
      <div className="hint">{title}</div>
      <div>{children}</div>
    </div>
  );
}

export function ReworkDetailPanel({
  problem,
  detail,
  onLocateTask,
  onReconcile,
  verifying = false,
  authorizationRequired = false,
  error = null,
  authorizationScope = null,
  hasAdoptedPlan = false,
  onVerify,
  onRetryVerification,
  onRequestAuthorization,
  onConfirmReverifyAuthorization,
  onApproveSingleTask,
  onStartSingleTask,
  onRevokeSingleTask,
  planHash = "",
  onRefresh,
}: ReworkDetailPanelProps) {
  const plan = problem.route_plan;
  const blockers = detail?.blockers || [];
  const executions = detail?.executions || [];
  const verifications = detail?.verifications || [];
  const latestVerification = verifications[verifications.length - 1];
  const latestExecution = executions[executions.length - 1];
  const verification = verificationView({
    problem,
    latestExecutionStatus: latestExecution?.status,
    latestVerificationResult: latestVerification?.result,
    verifying,
    authorizationRequired,
    hasAdoptedPlan,
  });
  return (
    <section className="surface rework-detail" data-testid="rework-detail" style={{ padding: 16 }} aria-label="问题详情">
      <div className="section-title">
        <span>{problem.title || "问题详情"}</span>
        <span className="hint">
          {PROBLEM_STATE_LABELS[problem.workflow_state]} · rev {problem.revision}
        </span>
      </div>
      <Section title="现象">
        <p style={{ margin: 0, whiteSpace: "pre-wrap" }}>{problem.detail}</p>
        <p className="hint" style={{ margin: "4px 0 0" }}>
          {problem.kind} · {problem.severity} · {problem.legacy_unbound ? "旧记录（只读待定位）" : "已绑定来源"}
        </p>
      </Section>
      <Section title="证据与规则">
        <div className="hint">证据 {problem.evidence_refs.length} 条</div>
        <div className="mono hint">{plan?.rule_id || "尚未诊断"}</div>
        <div className="hint">{plan?.reason || ""}</div>
      </Section>
      <Section title="责任目标">
        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
          {(plan?.target_refs || problem.source_refs).map((ref) => (
            <button
              key={`${ref.kind}:${ref.id}`}
              type="button"
              className="chip mono"
              onClick={() => ref.kind === "task" && onLocateTask?.(ref.id)}
              title={ref.id}
            >
              {ref.kind}:{ref.id}
            </button>
          ))}
          {!plan && <span className="muted">待诊断，不猜测目标</span>}
        </div>
        <div className="hint">责任角色：{plan?.owner_role || "待定"}</div>
      </Section>
      <Section title="完成条件与恢复点">
        <div className="hint">必需审批：{(plan?.required_approvals || []).join("、") || "无"}</div>
        <div className="hint">
          恢复检查点：{(plan?.resume_checks || []).map((ref) => `${ref.kind}:${ref.id}`).join("、") || "待定"}
        </div>
        <div className="hint" data-testid="rework-blockers">
          当前阻塞：{blockers.length ? blockers.map((item) => `${item.owner_kind}:${item.owner_id}`).join("、") : "无"}
        </div>
      </Section>
      {plan?.route === "task_repair" && (
        <Section title="单任务执行授权">
          <SingleTaskAuthorizationPanel
            problem={problem}
            authorizations={detail?.single_task_authorizations || []}
            planHash={planHash}
            busy={verifying}
            error={error}
            onApprove={onApproveSingleTask}
            onStart={onStartSingleTask}
            onRevoke={onRevokeSingleTask}
          />
        </Section>
      )}
      <Section title="尝试与复验">
        <div className="well" data-testid="rework-verification-status" data-state={verification.key} style={{ padding: 8, marginBottom: 8 }}>
          <strong>{verification.label}</strong>
          <div className="hint">{verification.detail}</div>
          {verification.key === "auth" && authorizationScope && (
            <div className="well" data-testid="rework-authorization-scope" style={{ padding: 8, marginTop: 6 }}>
              <div className="hint">
                限定范围：当前计划 <span className="mono">{authorizationScope.plan_hash.slice(0, 12)}</span>
                {' '}· 任务 {authorizationScope.task_codes.join("、") || "无"}
                {' '}· 检查 {authorizationScope.check_ids.join("、") || "无"}
              </div>
              <div className="hint">
                预算：仅使用当前剩余 {authorizationScope.budget_limit.toLocaleString()} tokens
                （已用 {authorizationScope.budget_used.toLocaleString()} / 总计 {authorizationScope.budget_total.toLocaleString()}），不新增或清除额度。
              </div>
              <div className="hint">授权仅本次、仅此问题、仅上述任务和检查；失败或完成后自动失效，不开放整次运行调度。</div>
            </div>
          )}
          <div style={{ display: "flex", gap: 8, marginTop: 6, flexWrap: "wrap" }}>
            {(verification.key === "pending" || verification.key === "running") && onVerify && (
              <button type="button" className="chip" data-testid="rework-start-verification"
                disabled={verifying || verification.key === "running"} onClick={() => onVerify()}>
                {verifying || verification.key === "running" ? "正在复验…" : "开始独立复验"}
              </button>
            )}
            {verification.key === "failed" && onRetryVerification && (
              <button type="button" className="chip" data-testid="rework-retry-verification" disabled={verifying} onClick={() => onRetryVerification()}>
                {verifying ? "正在提交…" : "重试复验"}
              </button>
            )}
            {verification.key === "auth" && authorizationScope && onConfirmReverifyAuthorization && (
              <button type="button" className="chip" data-testid="rework-confirm-reverify-authorization"
                disabled={verifying} onClick={() => onConfirmReverifyAuthorization(authorizationScope)}>
                {verifying ? "正在复验…" : "确认限定范围并开始复验"}
              </button>
            )}
            {verification.key === "auth" && !authorizationScope && onRequestAuthorization && (
              <button type="button" className="chip" data-testid="rework-request-authorization" onClick={() => onRequestAuthorization()}>
                去确认执行授权
              </button>
            )}
            {onRefresh && (
              <button type="button" className="chip" data-testid="rework-refresh-status" onClick={() => onRefresh()}>
                刷新状态
              </button>
            )}
          </div>
        </div>
        {error && (
          <p role="alert" data-testid="rework-detail-error" style={{ color: "#b42318" }}>
            {error}
          </p>
        )}
        {executions.length === 0 && <p className="muted">尚未开始修复。</p>}
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          {executions.map((execution) => (
            <li key={execution.execution_id}>
              第 {execution.round} 轮 · {execution.status} · {execution.repair_task_codes.join("、") || "无任务"}
            </li>
          ))}
        </ul>
        {verifications.length > 0 && (
          <ul style={{ margin: 0, paddingLeft: 18 }} data-testid="rework-verification-history">
            {verifications.map((item) => (
              <li key={item.verification_id}>
                {item.check_id} → {item.result} · {item.reviewer} ({item.reviewer_kind})
                {item.detail ? ` · ${item.detail}` : ""}
                {item.evidence_refs.length > 0 ? ` · 证据：${item.evidence_refs.join("、")}` : ""}
              </li>
            ))}
          </ul>
        )}
        {latestVerification && (
          <p className="hint" data-testid="rework-latest-verification">
            最近复验：{latestVerification.check_id} → {latestVerification.result}
          </p>
        )}
        {latestExecution?.status === "unknown" && onReconcile && (
          <div className="well" data-testid="rework-reconcile" style={{ padding: 8 }}>
            <div className="hint">上次执行结果未知，不会自动重放。请核对后明确处理：</div>
            <button type="button" className="chip" onClick={() => onReconcile("mark_failed")}>
              标记失败待重试
            </button>
            <button type="button" className="chip" onClick={() => onReconcile("mark_succeeded")}>
              标记已成功待复验
            </button>
          </div>
        )}
      </Section>
    </section>
  );
}

export default ReworkDetailPanel;