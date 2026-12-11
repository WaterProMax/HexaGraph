import type { ReactNode } from "react";
import type { ReworkDetailResponse, ReworkProblem } from "../../../api/types";
import { PROBLEM_STATE_LABELS } from "./reworkProjection";

type DetailData = Partial<ReworkDetailResponse>;

export type ReworkDetailPanelProps = {
  problem: ReworkProblem;
  detail?: DetailData;
  onLocateTask?: (code: string) => void;
  onReconcile?: (decision: "mark_failed" | "mark_succeeded") => void;
};

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rework-detail-section" data-testid={`rework-section-${title}`} style={{ marginBottom: 10 }}>
      <div className="hint">{title}</div>
      <div>{children}</div>
    </div>
  );
}

export function ReworkDetailPanel({ problem, detail, onLocateTask, onReconcile }: ReworkDetailPanelProps) {
  const plan = problem.route_plan;
  const blockers = detail?.blockers || [];
  const executions = detail?.executions || [];
  const verifications = detail?.verifications || [];
  const latestVerification = verifications[verifications.length - 1];
  const latestExecution = executions[executions.length - 1];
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
      <Section title="尝试与复验">
        {executions.length === 0 && <p className="muted">尚未开始修复。</p>}
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          {executions.map((execution) => (
            <li key={execution.execution_id}>
              第 {execution.round} 轮 · {execution.status} · {execution.repair_task_codes.join("、") || "无任务"}
            </li>
          ))}
        </ul>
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