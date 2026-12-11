import { useState } from "react";
import type { ReworkProblem, ReworkRoutePlan } from "../../../api/types";
import { decisionEnabled, executeEnabled, ROUTE_LABELS } from "./reworkProjection";

export type ReworkDecisionPanelProps = {
  problem: ReworkProblem;
  plan?: ReworkRoutePlan | null;
  actorKind?: "human" | "bot";
  busy?: boolean;
  error?: string | null;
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
  onDecide,
  onExecute,
  onRefresh,
}: ReworkDecisionPanelProps) {
  const [reason, setReason] = useState("");
  const needsReason = true;
  const canDecide = decisionEnabled(problem, actorKind) && !busy;
  const canExecute = executeEnabled(problem, actorKind) && !busy;
  return (
    <section className="surface rework-decision" data-testid="rework-decision" style={{ padding: 16 }} aria-label="返工决策">
      <div className="section-title">
        <span>决策</span>
        <span className="mono hint">rev {problem.revision}</span>
      </div>
      {plan && (
        <p className="hint" data-testid="rework-proposed-route">
          依据 {plan.rule_id}：{ROUTE_LABELS[plan.route] || plan.route}
          {plan.auto_executable ? "（满足自动执行条件）" : "（需人工批准）"}
        </p>
      )}
      {error && (
        <div className="well" role="alert" data-testid="rework-decision-error" style={{ padding: 10, marginBottom: 8 }}>
          {error}
          {onRefresh && (
            <button type="button" className="chip" onClick={onRefresh} style={{ marginLeft: 8 }}>
              刷新状态
            </button>
          )}
        </div>
      )}
      <label htmlFor="rework-reason" className="hint">
        理由（必填）
      </label>
      <textarea
        id="rework-reason"
        data-testid="rework-reason"
        value={reason}
        onChange={(event) => setReason(event.target.value)}
        rows={2}
        style={{ width: "100%", marginBottom: 8 }}
      />
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
        <button
          type="button"
          className="chip"
          disabled={!canDecide || (needsReason && !reason.trim())}
          onClick={() => onDecide?.("approve", reason)}
        >
          批准路线
        </button>
        <button
          type="button"
          className="chip"
          disabled={!canDecide || !reason.trim()}
          onClick={() => onDecide?.("request_evidence", reason)}
        >
          补证据
        </button>
        <button
          type="button"
          className="chip"
          disabled={!canDecide || !reason.trim()}
          onClick={() => onDecide?.("defer", reason)}
        >
          暂缓
        </button>
        <button
          type="button"
          className="chip"
          disabled={!canDecide || !reason.trim()}
          onClick={() => onDecide?.("reject", reason)}
        >
          拒绝
        </button>
        <button
          type="button"
          className="chip"
          data-testid="rework-execute"
          disabled={!canExecute}
          onClick={() => onExecute?.()}
          title="只调用合法 execute，不会乐观把节点改绿"
        >
          开始修复
        </button>
      </div>
      {actorKind !== "human" && <p className="hint">Bot 只能报告、诊断和复验，不能批准基线或启动执行。</p>}
    </section>
  );
}

export default ReworkDecisionPanel;