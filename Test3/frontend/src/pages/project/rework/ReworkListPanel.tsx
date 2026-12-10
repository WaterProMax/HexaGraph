import type { ReworkProblem } from "../../../api/types";
import { isClosed, PROBLEM_STATE_LABELS, sortProblems } from "./reworkProjection";

export type ReworkListPanelProps = {
  problems: ReworkProblem[];
  selectedId?: string | null;
  onSelect: (problemId: string) => void;
  projectionPending?: boolean;
};

function targetLabel(problem: ReworkProblem): string {
  const planTarget = problem.route_plan?.target_refs?.[0];
  const ref = planTarget || problem.source_refs[0];
  return ref ? `${ref.kind}:${ref.id}` : "待诊断";
}

export function ReworkListPanel({ problems, selectedId, onSelect, projectionPending = false }: ReworkListPanelProps) {
  const ordered = sortProblems(problems);
  const active = ordered.filter((problem) => !isClosed(problem));
  return (
    <section className="surface rework-list" data-testid="rework-list" style={{ padding: 16 }} aria-label="退回返工问题">
      <div className="section-title">
        <span>退回与返工</span>
        <span className="hint mono" data-testid="rework-active-count">
          {active.length} 活动
        </span>
      </div>
      {projectionPending && (
        <div className="well" role="status" data-testid="rework-projection-pending" style={{ padding: 10, marginBottom: 8 }}>
          状态投影待补偿，相关任务已暂停调度；刷新后重试。
        </div>
      )}
      {ordered.length === 0 ? (
        <p className="muted">没有登记的问题。</p>
      ) : (
        <ul className="rework-items" style={{ listStyle: "none", margin: 0, padding: 0 }}>
          {ordered.map((problem) => (
            <li key={problem.problem_id}>
              <button
                type="button"
                className={`chip rework-item ${selectedId === problem.problem_id ? "selected" : ""}`}
                data-testid={`rework-${problem.problem_id}`}
                aria-pressed={selectedId === problem.problem_id}
                onClick={() => onSelect(problem.problem_id)}
                title={problem.detail}
                style={{ width: "100%", justifyContent: "flex-start", marginBottom: 6 }}
              >
                <span className={`chip status-${problem.workflow_state}`}>
                  {PROBLEM_STATE_LABELS[problem.workflow_state]}
                </span>
                <span className="rework-title">{problem.title || problem.detail}</span>
                <span className="mono hint">{targetLabel(problem)}</span>
                {problem.legacy_unbound && <span className="hint">旧记录待定位</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default ReworkListPanel;