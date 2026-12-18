import type { ReworkProblem } from "../../../api/types";

type Gate = { id: string; kind: string; status: string; payload?: {
  problem_id?: string; candidate_id?: string; task?: string; revision_tasks?: string[];
  related_problem_ids?: string[]; local_revision_required?: boolean;
} };
type Task = { code: string; state: string; attempt?: { attempt_id?: string } };
type Row = { id: string; codes: string[]; state: "review" | "draft" | "diagnose" | "approved" };

export function revisionRows(gates: Gate[], problems: ReworkProblem[], tasks: Task[]) {
  const rows: Row[] = [];
  const covered = new Set<string>();
  const included = new Set<string>();
  const add = (row: Row) => {
    if (included.has(row.id)) return;
    rows.push(row);
    included.add(row.id);
    row.codes.forEach(code => covered.add(code));
  };
  for (const gate of gates) {
    const p = gate.payload;
    if (!p?.problem_id || gate.status !== "pending" || !p.local_revision_required) continue;
    if (p.candidate_id && p.revision_tasks?.length) {
      add({ id: p.problem_id, codes: p.revision_tasks, state: "review" });
      p.related_problem_ids?.forEach(id => included.add(id));
    }
  }
  for (const gate of gates) {
    const p = gate.payload;
    if (gate.status === "pending" && gate.kind === "重排提案" && p?.problem_id && p.task) {
      add({ id: p.problem_id, codes: [p.task], state: "draft" });
    }
  }
  for (const issue of [...problems].reverse()) {
    const code = issue.task_code;
    if (!code || covered.has(code) || !["plan_gap", "implementation_defect"].includes(issue.kind)
        || !["planned", "needs_triage", "needs_decision"].includes(issue.workflow_state) || issue.latest_execution_id) continue;
    const task = tasks.find(t => t.code === code);
    if (!task || !["failed", "needs_human"].includes(task.state)
        || (issue.source_attempt && issue.source_attempt !== task.attempt?.attempt_id)) continue;
    const approved = gates.some(g => g.status === "approved" && g.payload?.local_revision_required
      && g.payload.revision_tasks?.includes(code) && (g.payload.problem_id === issue.problem_id
        || g.payload.related_problem_ids?.includes(issue.problem_id)));
    add({ id: issue.problem_id, codes: [code], state: approved ? "approved" : "diagnose" });
  }
  return rows.sort((a, b) => Number(a.state === "approved") - Number(b.state === "approved"));
}

export function RevisionInbox({ rows, busy, onOpen }: {
  rows: Row[]; busy: boolean; onOpen: (id: string) => void;
}) {
  if (!rows.length) return null;
  const review = rows.find(r => r.state === "review");
  const labels = { review: "审查计划差异", draft: "查看修订建议", diagnose: "核对失败原因", approved: "已批准，待恢复" };
  const pending = rows.filter(r => r.state !== "approved").length;
  return (
    <section className="revision-inbox glass-panel" aria-label="修订与返工">
      <h2 className="revision-inbox-title">修订与返工 · {pending} 项待处理</h2>
      <ul className="revision-inbox-list">
        {rows.map(row => (
          <li key={row.id}>
            <div className="revision-inbox-code">{row.codes.join("、")}</div>
            {row.state === "approved" ? <span className="revision-inbox-approved">{labels.approved}</span>
              : <button
                  type="button"
                  className={row.state === "review" ? "revision-inbox-primary" : "revision-inbox-action"}
                  disabled={busy}
                  aria-label={labels[row.state] + " " + row.codes.join("、")}
                  onClick={() => onOpen(row.id)}
                >{labels[row.state]}</button>}
          </li>
        ))}
      </ul>
      <p className="revision-inbox-hint">
        {review ? "同一份计划只需审查一次。请先处理计划差异，再处理其余建议。" : "已批准的任务无需重复审批。"}
        恢复执行需要单独确认。
      </p>
    </section>
  );
}
