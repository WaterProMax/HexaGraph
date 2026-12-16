import { Alert, Button, Checkbox, Input, InputNumber, Modal } from "antd";
import { useRef, useState } from "react";
import { api } from "../../api/client";
import "./runBudget.css";

type TaskBudget = { task_code: string; title?: string; state?: string; used: number; base_limit: number; approved_extra?: number; effective_limit?: number };
const finished = (task: TaskBudget) => ["done", "cancelled", "skipped"].includes(task.state || "");
const limit = (task: TaskBudget) => task.effective_limit ?? task.base_limit + (task.approved_extra || 0);
const fmt = (value: number) => value.toLocaleString();
const taskStates: Record<string, string> = { done: "已完成", ready: "可执行", pending: "待依赖", blocked: "阻塞", needs_human: "待人工", failed: "失败", running: "执行中", verifying: "验收中", stale: "待复验" };

export function RunBudgetDialog({ run: currentRun, onClose, onChange, initialTaskCodes = [] }: {
  run: any; onClose: () => void; onChange: () => void; initialTaskCodes?: string[];
}) {
  const [run] = useState(currentRun);
  const [extraRun, setExtraRun] = useState(0);
  const [reason, setReason] = useState("");
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState<any>(null);
  const [search, setSearch] = useState("");
  const retry = useRef({ content: "", id: "" });
  const tasks: TaskBudget[] = run.task_budget_usage || [];
  const used = run.execution_budget?.used || 0;
  const current = run.execution_budget?.limit || 0;
  const reserved = Number(run.execution_budget?.reserved) || 0;
  const estimated = Number(run.execution_budget?.estimated_tokens) || 0;
  const after = current ? current + extraRun : 0;
  const active = ["preparing", "executing", "accepting", "starting", "waiting_rework", "paused"].includes(run.automation?.status);
  const insufficient = Boolean(current && after <= used);
  const canSave = !saved && !busy && !active && !["done", "terminated"].includes(run.status) && ack && extraRun > 0 && !insufficient;
  async function save() {
    setBusy(true); setError("");
    const content = JSON.stringify({ plan_hash: run.plan_hash, expected_revision: run.revision, expected_run_limit: current,
      additional_run_tokens: extraRun, additional_task_tokens: {}, reason: reason.trim(), confirm_budget_increase: true });
    if (retry.current.content !== content) retry.current = { content, id: crypto.randomUUID() };
    try {
      const response = await api.approveBudget(run.id, { ...JSON.parse(content), request_id: retry.current.id });
      setSaved(response.approval); onChange();
    } catch (cause) { setError(cause instanceof Error ? cause.message : "项目总预算未能增加，请刷新后重试"); }
    finally { setBusy(false); }
  }
  const shown = tasks.filter(task => `${task.task_code} ${task.title || ""}`.toLowerCase().includes(search.toLowerCase()));
  const openTasks = tasks.filter(task => !finished(task));
  return <Modal className="run-budget-modal" rootClassName="run-budget-modal" title="增加项目总预算" open centered width={920} closable={!busy} maskClosable={!busy} onCancel={onClose}
    afterOpenChange={open => { if (open && initialTaskCodes.length) document.getElementById(`task-spend-${run.id}-${initialTaskCodes[0]}`)?.scrollIntoView?.({ block: "center" }); }}
    styles={{ body: { maxHeight: "calc(100dvh - 320px)", overflowY: "auto" } }}
    footer={<div className="automation-budget-footer">
      {error && <Alert type="error" showIcon message={error} />}
      <Button size="large" aria-label={saved ? "关闭，返回恢复执行" : "取消"} disabled={busy} onClick={onClose}>{saved ? "关闭，返回恢复执行" : "取消"}</Button>
      {!saved && <Button type="primary" size="large" loading={busy} disabled={!canSave} onClick={() => void save()}>确认增加总预算（不启动）</Button>}
    </div>}>
    {saved ? <Alert type="success" showIcon message="项目总预算已增加，执行仍保持停止"
      description={`运行总上限：${saved.after ? fmt(saved.after) : "未设上限"} tokens。已消耗不会清零。关闭后如需继续，请单独确认恢复执行。`} /> : <>
      {current && used >= current && <Alert type="warning" showIcon message="项目运行预算已用完。增加总预算不会启动执行，也不会清零已消耗。" />}
      {active && <Alert type="warning" showIcon message="请先在自动执行面板点击停止，等待任务结束并刷新，再增加项目总预算。" />}
      <section className="automation-budget-card" aria-label="项目运行预算">
        <strong>项目运行预算</strong>
        <div className="automation-budget-metrics">
          <span>已消耗 <b>{fmt(used)}</b></span>
          <span>当前上限 <b>{current ? fmt(current) : "未设上限"}</b></span>
          <span>剩余预算 <b>{current ? fmt(Math.max(0, current - used - reserved)) : "未设上限"}</b></span>
          {reserved > 0 && <span>当前预留 <b>{fmt(reserved)}</b></span>}
          {estimated > 0 && <span>其中未知结果保守核账 <b>{fmt(estimated)}</b></span>}
        </div>
        {after > 0 && <div className="automation-budget-meter" role="progressbar" aria-label="项目运行预算使用进度" aria-valuenow={Math.min(100, Math.round(used / after * 100))} aria-valuemin={0} aria-valuemax={100}><span style={{ width: `${Math.min(100, used / after * 100)}%` }} /></div>}
        <label>本次增加的总额度（tokens）</label>
        <InputNumber aria-label="增加项目总预算" min={0} max={1e12} precision={0} step={1000000} value={extraRun} disabled={busy || !current} onChange={value => setExtraRun(Number(value) || 0)} />
        <strong>调整后总上限：{after ? fmt(after) : "未设上限"} tokens；调整后剩余：{after ? fmt(Math.max(0, after - used - reserved)) : "未设上限"}</strong>
        {insufficient && <Alert type="warning" showIcon message="增加后的总上限仍不超过已消耗，请提高本次增加的总额度。" />}
      </section>
      <label htmlFor="budget-approval-reason">调整原因（选填）</label>
      <Input.TextArea id="budget-approval-reason" aria-label="增加总预算理由" placeholder="可留空。系统会记录增加额度、时间和确认人。" rows={2} maxLength={2000} value={reason} disabled={busy} onChange={event => setReason(event.target.value)} />
      <div className={`automation-confirmation-check${ack ? " is-checked" : ""}`}>
        <Checkbox checked={ack} disabled={busy} onChange={event => setAck(event.target.checked)} aria-label="确认增加总预算">
          <strong>确认增加项目总预算（必选）</strong>
          <span className="automation-confirmation-detail">本次增加 {fmt(extraRun)} tokens。已消耗不会清零。这次只提高项目运行预算，不会启动执行，也不会给单个任务手工分配额度。</span>
        </Checkbox>
      </div>
    </>}
    <details className="automation-budget-details" open={initialTaskCodes.length > 0}><summary>查看任务消耗（{openTasks.length} 个未完成 / {tasks.length} 项）</summary>
      <p className="hint">任务软上限由系统在项目总预算内自动评估。这里只展示已消耗，不在此为单个任务填写额度。</p>
      <Input aria-label="筛选任务消耗" placeholder="搜索编号或任务名称" value={search} onChange={event => setSearch(event.target.value)} />
      <div className="automation-budget-table"><table><thead><tr><th>任务</th><th>状态</th><th>已消耗</th><th>当前软上限</th></tr></thead>
        <tbody>{shown.map(task => <tr key={task.task_code} id={`task-spend-${run.id}-${task.task_code}`}><td title={task.title}>{task.task_code} {task.title}</td><td>{taskStates[task.state || ""] || task.state}</td><td>{fmt(task.used)}</td><td>{fmt(limit(task))}</td></tr>)}</tbody></table></div>
    </details>
    <details className="automation-budget-details"><summary>总预算调整记录（{run.budget_approvals?.length || 0} 条）</summary>
      {!(run.budget_approvals?.length) && <p>还没有通过此入口增加过项目总预算。历史人工任务额度记录仍可追溯，不会再次生效。</p>}
      {[...(run.budget_approvals || [])].reverse().map((item: any) => <div className="automation-task-credit" key={item.request_id}>
        <strong>{new Date(item.approved_at * 1000).toLocaleString()} · {item.actor}</strong>
        <span>总上限 {fmt(item.before)} → {fmt(item.after)}{item.tasks?.length ? `；历史任务记录 ${item.tasks.map((task: any) => `${task.task_code} +${fmt(task.additional_tokens)}`).join("、")}` : ""}</span><span>{item.reason}</span>
      </div>)}
    </details>
  </Modal>;
}
