import { useState } from "react";
import { Alert, Button, Checkbox } from "antd";
import { CheckOutlined, PlayCircleOutlined } from "@ant-design/icons";
import type { ReworkPreviewResponse } from "../../../api/types";
import "./reworkPlan.css";
import { revisionExecutionFeedback, type ExecutionTask } from "../automationFeedback";

type ApprovalProps = {
  preview: ReworkPreviewResponse | undefined;
  busy: boolean;
  onApprove: (gateId: string, revision: number, carryCredits?: boolean) => void;
  onContinue?: () => void;
  run?: any;
  tasks?: ExecutionTask[];
};

// The initial diagnosis can be a code defect. Only the latest explicitly
// linked local candidate may replace that route in the review controls.
export function scopedReview(preview: ReworkPreviewResponse | undefined, run: any): boolean {
  const candidate = preview?.candidate;
  if (!candidate || !preview?.problem || !["pending", "adopted"].includes(candidate.status)) return false;
  const gate = [...(run?.gates || [])].reverse().find(g => g.kind === "PLAN基线确认");
  return Boolean(gate && gate.id === candidate.gate_id && gate.payload?.candidate_id === candidate.candidate_id
    && gate.payload?.local_revision_required && (gate.payload?.problem_id === preview.problem.problem_id
      || gate.payload?.related_problem_ids?.includes(preview.problem.problem_id))
    && gate.status === (candidate.status === "pending" ? "pending" : "approved"));
}

export function ReworkPlanActions({ preview, busy, onApprove, onContinue, run, tasks }: ApprovalProps) {
  const [carryFor, setCarryFor] = useState<string>();
  if (preview?.plan && preview.plan.route !== "plan_rework" && !scopedReview(preview, run)) return null;
  const candidate = preview?.candidate;
  const credits = Object.entries(candidate?.carryable_credits || {}).filter(([, amount]) => amount > 0);
  const creditKey = JSON.stringify([candidate?.candidate_id, candidate?.run_revision, credits]);
  if (candidate?.status === "pending" && candidate.gate_id) return <div className="rework-plan-actions">
    {credits.length ? <Checkbox checked={carryFor === creditKey} disabled={busy}
      onChange={e => setCarryFor(e.target.checked ? creditKey : undefined)}>
      沿用原已批准的追加额度（{credits.map(([code, value]) => code + " +" + value.toLocaleString()).join("、")} tokens）。
      消耗保留，总预算不变。未勾选时，修订任务按基础额度计算。
    </Checkbox> : <span className="rework-plan-action-note">确认本次修改后，再确认恢复任务。</span>}
    <Button type="primary" size="large" icon={<CheckOutlined />} loading={busy} disabled={busy}
      aria-label={busy ? "正在批准新计划" : "确认差异并批准新计划"}
      data-testid="approve-rework-plan" onClick={() => carryFor === creditKey ? onApprove(candidate.gate_id!, candidate.run_revision, true) : onApprove(candidate.gate_id!, candidate.run_revision)}>
      {busy ? "正在批准新计划…" : "确认差异并批准新计划"}
    </Button>
  </div>;
  const progress = revisionExecutionFeedback(run, tasks, preview?.plan_changes?.map(item => item.task_code));
  if (candidate?.status === "adopted" && onContinue) return <div className="rework-plan-actions">
    {progress && !progress.canContinue && <span className="rework-plan-action-note" role="status">{progress.title}，无需重复提交。</span>}
    <Button type="primary" size="large" icon={<PlayCircleOutlined />}
      disabled={busy || Boolean(progress && !progress.canContinue)} aria-label={progress?.button || "下一步：确认恢复执行"}
      onClick={onContinue} data-testid="continue-after-rework-approval">{progress?.button || "下一步：确认恢复执行"}</Button></div>;
  return null;
}

export function ReworkPlanPanel({ preview, busy, onApprove, onContinue, run, tasks, showActions = true }: ApprovalProps & { showActions?: boolean }) {
  if (!preview?.plan_changes?.length || (preview.plan && preview.plan.route !== "plan_rework" && !scopedReview(preview, run))) return null;
  const candidate = preview.candidate;
  const localRevision = preview.plan_changes.some((item) => item.field_changes?.length);
  const progress = revisionExecutionFeedback(run, tasks, preview.plan_changes.map(item => item.task_code));
  const hasNewGate = candidate?.status === "adopted" && run?.gates?.some((g: any) => g.status === "pending"
    && (g.payload?.candidate_id || preview.plan_changes?.some(change => change.task_code === g.payload?.task)));
  const fieldNames: Record<string, string> = { prepared_test: "测试代码差异（确认恢复后应用，仍需验收与评审）", new_task: "新增上游补修任务", inputs: "任务输入", depends_on: "前置任务", description: "任务说明与契约", write_set: "允许写入的文件", acceptance: "验收命令与断言" };
  return <section className="surface" style={{ padding: 16 }} data-testid="rework-plan-diff" aria-label="退回计划修改差异">
    <div className="section-title">{hasNewGate ? "上次已批准的修订" : candidate?.status === "adopted" ? "已批准的计划" : localRevision ? "局部任务修订" : "退回到任务计划"}：{preview.plan_changes.length} 个任务{candidate?.status === "adopted" ? "" : localRevision ? "需确认修改" : "的依赖需修订"}</div>
    {candidate?.status !== "adopted" && <p className="hint">保留已完成产物、尝试记录和已消耗预算。批准计划后仍需单独确认执行。</p>}
    {preview.plan_changes.some(c => c.field_changes?.some(f => f.field === "new_task")) &&
      <Alert type="info" showIcon message="本次包含上游接口补修" description="上游补修通过后，依赖它的任务才能开始。请核对新增任务、源码写入范围及验收要求。" />}
    <p>涉及任务：{preview.plan_changes.map(item => item.task_code).join("、")}</p>
    {candidate?.status === "pending" && localRevision && <ul className="revision-summary">
      {preview.plan_changes.map(change => {
        const fields = change.field_changes || [];
        const scope = fields.find(f => f.field === "write_set");
        const files = scope && Array.isArray(scope.after) && Array.isArray(scope.before)
          ? scope.after.filter(path => !(scope.before as string[]).includes(path)) : [];
        const addedTask = fields.find(f => f.field === "new_task")?.after as { write_set?: string[] } | undefined;
        const draft = fields.find(f => f.field === "prepared_test");
        return <li key={change.task_code}><b>{change.task_code}</b> {addedTask ? "新增上游补修" : change.title}
          {draft && <strong> · 含测试代码修改 {String(draft.before)}</strong>}
          {change.added?.length > 0 && "，等待 " + change.added.join("、") + " 通过"}
          {(addedTask?.write_set || files).length > 0 && "，申请写入 " + (addedTask?.write_set || files).join("、")}
        </li>;
      })}
    </ul>}
    {candidate?.status === "adopted" && !hasNewGate && <div role="status" className="rework-plan-success"><Alert type="success" showIcon
      message="审批成功：新计划已批准并生效" description="计划审批与任务恢复分别确认。已完成结果和历史记录保留。" /></div>}
    {candidate?.status === "adopted" && progress && <Alert type={progress.type} showIcon role="status" data-testid="rework-execution-progress"
      message={progress.title} description={progress.detail} style={{ marginBottom: 16 }} />}
    <div style={{ maxHeight: 320, overflow: "auto" }}>
      {preview.plan_changes.map((item) => <div key={item.task_code} className="well" style={{ padding: 8, marginBottom: 6 }}>
        <strong>{item.task_code} {item.title}</strong>
        {item.field_changes?.length ? item.field_changes.map(change => <details key={change.field} open>
          <summary>{fieldNames[change.field] || change.field}</summary>
          <div>修改前：</div><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{typeof change.before === "string" ? change.before : JSON.stringify(change.before, null, 2)}</pre>
          <div>修改后：</div><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{typeof change.after === "string" ? change.after : JSON.stringify(change.after, null, 2)}</pre>
        </details>) : <><div>原依赖：{item.before.join("、") || "无"}</div><div>新依赖：{item.after.join("、") || "无"}</div></>}
        <div className="hint">{item.reason}</div>
      </div>)}
    </div>
    {!candidate && <p>{localRevision ? "已自动带入 Agent 修订理由，人工备注可留空。" : "请核对修订说明。"}点击下方“生成修订计划候选”，再审查差异并人工批准新计划。</p>}
    {showActions && <ReworkPlanActions preview={preview} busy={busy} onApprove={onApprove} onContinue={onContinue} run={run} tasks={tasks} />}
  </section>;
}
