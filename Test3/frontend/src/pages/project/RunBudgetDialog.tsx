import { Alert, Button, Checkbox, Input, InputNumber, Modal, Select } from "antd";
import { useRef, useState } from "react";
import { api } from "../../api/client";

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
  const [extras, setExtras] = useState<Record<string, number>>({});
  const [selected, setSelected] = useState<string[]>(() => (currentRun.task_budget_usage || [])
    .filter((task: TaskBudget) => initialTaskCodes.includes(task.task_code) && !finished(task)).map((task: TaskBudget) => task.task_code));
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
  const unlimited = !current && tasks.every(task => !limit(task));
  const after = current ? current + extraRun : 0;
  const additions = Object.fromEntries(selected.filter(code => extras[code] > 0).map(code => [code, extras[code]]));
  const totalTaskExtra = Object.values(additions).reduce((sum, amount) => sum + amount, 0);
  const invalidTasks = tasks.filter(task => additions[task.task_code] && limit(task) + additions[task.task_code] <= task.used);
  const insufficient = Boolean(current && (after <= used || totalTaskExtra > after - used));
  const active = ["preparing", "executing", "accepting", "starting", "waiting_rework", "paused"].includes(run.automation?.status);
  const ended = ["done", "terminated"].includes(run.status);
  const taskError = (task: TaskBudget) => `${task.task_code}：追加后上限 ${fmt(limit(task) + additions[task.task_code])}，已消耗 ${fmt(task.used)}；本次至少追加 ${fmt(task.used - limit(task) + 1)}，还需增加 ${fmt(task.used - limit(task) + 1 - additions[task.task_code])} tokens。`;
  const locateTask = (code: string) => {
    const element = document.getElementById(`task-credit-${run.id}-${code}`);
    element?.scrollIntoView?.({ block: "center" }); element?.querySelector("input")?.focus();
  };
  const otherBlockers = [
    ...(active ? ["请先停止执行，等待当前任务结束后重新打开此窗口。"] : []),
    ...(ended ? ["运行已结束，不能追加执行额度。"] : []),
    ...(!extraRun && !totalTaskExtra ? ["请填写至少一项大于 0 的追加额度。"] : []),
    ...(insufficient ? ["运行总额度不足，请增加总额度，使余额覆盖本次任务追加量。"] : []),
    ...(!ack ? ["请勾选“确认本次额度调整”。"] : []),
  ];
  const canSave = !saved && !busy && !active && !["done", "terminated"].includes(run.status) && ack
    && (extraRun > 0 || totalTaskExtra > 0) && !insufficient && !invalidTasks.length;
  async function save() {
    setBusy(true); setError("");
    const content = JSON.stringify({ plan_hash: run.plan_hash, expected_revision: run.revision, expected_run_limit: current,
      additional_run_tokens: extraRun, additional_task_tokens: additions, reason: reason.trim(), confirm_budget_increase: true });
    if (retry.current.content !== content) retry.current = { content, id: crypto.randomUUID() };
    try {
      const response = await api.approveBudget(run.id, { ...JSON.parse(content), request_id: retry.current.id });
      setSaved(response.approval); onChange();
    } catch (cause) { setError(cause instanceof Error ? cause.message : "额度审批失败，请刷新后重试"); }
    finally { setBusy(false); }
  }
  const shown = tasks.filter(task => `${task.task_code} ${task.title || ""}`.toLowerCase().includes(search.toLowerCase()));
  return <Modal title={unlimited ? "模型消耗" : "额度管理与追加审批"} open centered width={920} closable={!busy} maskClosable={!busy} onCancel={onClose}
    afterOpenChange={open => { if (open && initialTaskCodes.length) document.getElementById(`task-credit-${run.id}-${initialTaskCodes[0]}`)?.scrollIntoView?.({ block: "center" }); }}
    styles={{ body: { maxHeight: "calc(100dvh - 320px)", overflowY: "auto" } }}
    footer={unlimited ? <Button onClick={onClose}>关闭</Button> : <div className="automation-budget-footer">
      {error && <Alert type="error" showIcon message={error} />}
      {!saved && !busy && (invalidTasks.length > 0 || otherBlockers.length > 0) && <div className="automation-budget-blockers" aria-live="polite" data-testid="budget-submit-blockers">
        <strong>暂不能确认：</strong>
        {invalidTasks.map(task => <div key={task.task_code} className="automation-budget-blocker-row">
          <span>{taskError(task)}</span><Button size="small" danger onClick={() => locateTask(task.task_code)}>修改 {task.task_code}</Button>
        </div>)}
        {otherBlockers.map(text => <div key={text}>{text}</div>)}
      </div>}
      <Button size="large" aria-label={saved ? "关闭，返回恢复执行" : "取消"} disabled={busy} onClick={onClose}>{saved ? "关闭，返回恢复执行" : "取消"}</Button>
      {!saved && <Button type="primary" size="large" loading={busy} disabled={!canSave} onClick={() => void save()}>确认追加额度（不启动）</Button>}
    </div>}>
    {unlimited ? <Alert type="info" showIcon message="运行与任务额度均未设上限"
      description={`累计消耗 ${fmt(used)} tokens`} /> : saved ? <Alert type="success" showIcon message="追加额度已生效，执行仍保持停止"
      description={`运行总上限：${saved.after ? fmt(saved.after) : "未设上限"} tokens；任务额度调整 ${saved.tasks.length} 项。关闭后请在自动执行面板重新确认恢复。`} /> : <>
      <Alert type={current && used >= current ? "warning" : "info"} showIcon
        message={current && used >= current ? "运行总预算已耗尽，需要人工追加后再恢复" : "运行总额度和任务额度分别控制，可在此分别追加"}
        description="任务额度仍受运行总额度约束。原消耗、完成产物和历史保留；追加审批不会自动恢复执行。" />
      {active && <Alert type="warning" showIcon message="请先在自动执行面板点击停止，等待任务结束并刷新，再提交额度审批。" />}
      <section className="automation-budget-card" aria-label="运行总额度">
        <strong>运行总额度</strong>
        <div className="automation-budget-metrics"><span>累计消耗 <b>{fmt(used)}</b></span><span>当前上限 <b>{current ? fmt(current) : "未设上限"}</b></span><span>剩余 <b>{current ? fmt(Math.max(0, current - used)) : "未设上限"}</b></span></div>
        <label>本次追加运行总额度（tokens）</label>
        <InputNumber aria-label="追加运行总额度" min={0} max={1e12} precision={0} step={1000000} value={extraRun} disabled={busy || !current} onChange={value => setExtraRun(Number(value) || 0)} />
        <strong>追加后总上限：{after ? fmt(after) : "未设上限"} tokens；追加后剩余：{after ? fmt(Math.max(0, after - used)) : "未设上限"}</strong>
      </section>
      <section className="automation-budget-card" aria-label="任务追加额度">
        <strong>任务追加额度</strong>
        <p className="hint">可选择任何未完成任务，不必等到它报预算错误。已批准额度计入当前上限，不会重复追加。</p>
        <Select mode="multiple" showSearch aria-label="选择追加额度的任务" placeholder="搜索任务编号或名称" optionFilterProp="label" value={selected}
          disabled={busy} onChange={setSelected} options={tasks.filter(task => !finished(task)).map(task => ({ value: task.task_code, label: `${task.task_code} ${task.title || ""}` }))} />
        {tasks.filter(task => selected.includes(task.task_code)).map(task => <div className="automation-task-credit" key={task.task_code} id={`task-credit-${run.id}-${task.task_code}`}>
          <strong>{task.task_code} {task.title}</strong>
          <span>消耗 {fmt(task.used)} / 当前上限 {fmt(limit(task))}；其中已批准追加 {fmt(task.approved_extra || 0)}</span>
          {task.used >= limit(task) && <strong className="automation-task-minimum">至少追加 {fmt(task.used - limit(task) + 1)} tokens 才有剩余额度，请同时考虑后续执行所需余量。</strong>}
          <InputNumber aria-label={`${task.task_code} 追加额度`} aria-invalid={invalidTasks.includes(task)}
            status={invalidTasks.includes(task) ? "error" : undefined} min={0} max={1e12} precision={0} step={100000} value={extras[task.task_code] || 0} disabled={busy}
            onChange={value => setExtras(previous => ({ ...previous, [task.task_code]: Number(value) || 0 }))} />
          <span>追加后任务上限：{fmt(limit(task) + (extras[task.task_code] || 0))}</span>
          {invalidTasks.includes(task) && <div role="alert" className="automation-task-credit-error">{taskError(task)}</div>}
        </div>)}
        {insufficient && <Alert type="warning" showIcon message="追加后的运行总额度不足，请增加总额度，使剩余额度大于零并覆盖本次任务追加额度。" />}
      </section>
      <label htmlFor="budget-approval-reason">备注（选填）</label>
      <Input.TextArea id="budget-approval-reason" aria-label="追加额度理由" placeholder="可留空，系统会自动记录追加额度、时间和确认人" rows={2} maxLength={2000} value={reason} disabled={busy} onChange={event => setReason(event.target.value)} />
      <div className={`automation-confirmation-check${ack ? " is-checked" : ""}`}>
        <Checkbox checked={ack} disabled={busy} onChange={event => setAck(event.target.checked)} aria-label="确认追加额度">
          <strong>确认本次额度调整（必选）</strong>
          <span className="automation-confirmation-detail">运行总额度追加 {fmt(extraRun)}，任务额度追加 {fmt(totalTaskExtra)} tokens。消耗不会清零；本次仅批准额度，恢复执行仍需单独确认。</span>
        </Checkbox>
      </div>
    </>}
    <details className="automation-budget-details"><summary>查看全部任务消耗（{tasks.length} 项）</summary>
      <Input aria-label="筛选任务消耗" placeholder="搜索编号或任务名称" value={search} onChange={event => setSearch(event.target.value)} />
      <div className="automation-budget-table"><table><thead><tr><th>任务</th><th>状态</th><th>已消耗</th><th>当前上限</th></tr></thead>
        <tbody>{shown.map(task => <tr key={task.task_code}><td title={task.title}>{task.task_code} {task.title}</td><td>{taskStates[task.state || ""] || task.state}</td><td>{fmt(task.used)}</td><td>{limit(task) ? fmt(limit(task)) : "未设上限"}</td></tr>)}</tbody></table></div>
    </details>
    <details className="automation-budget-details"><summary>额度审批历史（{run.budget_approvals?.length || 0} 条）</summary>
      {!(run.budget_approvals?.length) && <p>暂无通过此入口提交的审批；此前任务已批准额度仍计入各任务当前上限。</p>}
      {[...(run.budget_approvals || [])].reverse().map((item: any) => <div className="automation-task-credit" key={item.request_id}>
        <strong>{new Date(item.approved_at * 1000).toLocaleString()} · {item.actor}</strong>
        <span>总额度 {fmt(item.before)} → {fmt(item.after)}；追加任务 {item.tasks.map((task: any) => `${task.task_code} +${fmt(task.additional_tokens)}`).join("、") || "无"}</span><span>{item.reason}</span>
      </div>)}
    </details>
  </Modal>;
}
