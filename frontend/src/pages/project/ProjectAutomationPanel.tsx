import { Alert, Button, Checkbox, InputNumber, Modal } from "antd";
import { PlayCircleOutlined, StopOutlined, WalletOutlined } from "@ant-design/icons";
import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import "./projectAutomation.css";
import { RunBudgetDialog } from "./RunBudgetDialog";
import { NativePreview } from "./NativePreview";
import type { LocalRunStatus } from "../../api/types";
import { AUTOMATION_ACTIVE, type ExecutionTask } from "./automationFeedback";
import { ProductVerificationPanel, type ProductPreview } from "./ProductVerificationPanel";

const LABELS: Record<string, string> = {
  preparing: "准备执行环境", executing: "Bot 正在执行任务", accepting: "集成验收中",
  starting: "启动应用中", completed: "自动执行完成", blocked: "自动执行受阻",
  interrupted: "自动执行已中断", paused: "自动执行已暂停",
  waiting_rework: "等待返工修复", waiting_decision: "等待人工决定",
};

export function ProjectAutomationPanel({ run, tasks = [], onChange, confirmationRequest, onConfirmationHandled }: {
  run: any; tasks?: ExecutionTask[]; onChange: () => void; confirmationRequest?: { runId: string; nonce: number; planHash?: string };
  onConfirmationHandled?: (request: { runId: string; nonce: number }) => void;
}) {
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<ProductPreview>({});
  const [delivery, setDelivery] = useState<LocalRunStatus["delivery"]>();
  const [extraTokens, setExtraTokens] = useState<Record<string, number>>({});
  const [reconcileOld, setReconcileOld] = useState(false);
  const [budgetOpen, setBudgetOpen] = useState(false);
  const [budgetTasks, setBudgetTasks] = useState<string[]>([]);
  const [receipt, setReceipt] = useState<{ runId: string; planHash: string; approvedAt?: number; recovery: boolean }>();
  const [waitingConfirmation, setWaitingConfirmation] = useState(false);
  const consumedConfirmation = useRef<string>();
  const confirmationKey = confirmationRequest?.runId === run?.id ? `${confirmationRequest?.runId}:${confirmationRequest?.nonce}` : undefined;
  const gate = [...(run?.gates || [])].reverse().find((item: any) => item.kind === "PLAN基线确认");
  const state = run?.automation;
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const recorded = Array.isArray(state?.services) ? state.services : [];
    setPreview({ services: recorded, checked: false });
    setDelivery(undefined);
    if (!run?.project_id || (state?.status !== "completed" && !(run?.status === "done" && state?.phase === "starting_application"))) return;
    async function poll() {
      try {
        const current: LocalRunStatus = await api.projectLocalRun(run.project_id);
        if (current.delivery) {
          if (!cancelled) {
            setDelivery(current.delivery);
            setPreview({ checked: true, status: "external_preview", services: [], reason: "" });
          }
          return;
        }
        if (!cancelled) {
          setPreview({
            checked: true, status: current.status,
            services: current.status === "running" ? (current.services || []) : [],
            error: current.error, reason: current.reason,
          });
        }
      } catch (reason) {
        if (!cancelled) setPreview({
          checked: true, status: "failed", services: [],
          error: reason instanceof Error ? reason.message : "读取预览运行状态失败",
        });
      }
      if (!cancelled) timer = setTimeout(() => void poll(), 2500);
    }
    void poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [run?.id, run?.project_id, run?.status, state?.phase, state?.status]);
  const recordedServices = Array.isArray(state?.services) ? state.services : [];
  const effectivePreview: ProductPreview = preview.checked
    ? preview
    : { status: recordedServices.some((service: any) => service.status === "running") ? "running" : undefined, services: recordedServices, checked: false };
  const pending = state && AUTOMATION_ACTIVE.has(state.status);
  const currentTasks = tasks.filter(task => ["running", "verifying"].includes(task.state));
  const localRevisionTasks = [...new Set((run?.gates || []).filter((item: any) => item.status === "pending" && item.payload?.local_revision_required)
    .flatMap((item: any) => item.payload.revision_tasks || [item.payload.task]).filter(Boolean))];
  const recovering = state && ["blocked", "interrupted", "waiting_decision"].includes(state.status);
  const finalStage = String(run?.stage) === "8" && !run?.reconciliation_tasks?.length && !run?.recoverable_tasks?.length
    && tasks.length > 0 && tasks.every(task => task.state === "done");
  const launchBlocked = recovering && state.phase === "starting_application";
  const deliveryGate = gate?.payload?.delivery_repair;
  const deliveryApproved = deliveryGate && gate.status === "approved" && run?.plan_hash !== state?.plan_hash;
  const resumeAcceptance = recovering && finalStage && !launchBlocked && !deliveryGate;
  const needsRecoveryAck = !resumeAcceptance && Boolean(run?.reconciliation_tasks?.length || run?.recovery_pending
    || (recovering && run?.recoverable_tasks?.length) || ["TimeoutError", "LocalRunError", "AutomationError"].includes(state?.error_type));
  const startLabel = resumeAcceptance ? "继续最终验收" : recovering ? "恢复执行" : state ? "重新确认并自动执行" : gate?.status === "approved" ? "授权并开始本机执行" : "批准并自动执行";
  const hasOtherPendingGate = (run?.gates || []).some((item: any) => item.status === "pending" && item.id !== gate?.id && !(resumeAcceptance && item.kind === "验收确认"));
  const currentPlanExecuting = pending && state?.plan_hash === run?.plan_hash;
  const confirmationAlreadyEffective = currentPlanExecuting && !hasOtherPendingGate && !run?.recoverable_tasks?.length && !run?.reconciliation_tasks?.length;
  const waitingForNewConfirmation = waitingConfirmation && !confirmationAlreadyEffective;
  const canStart = gate && ["pending", "approved"].includes(gate.status)
    && (!gate.payload?.candidate_id || gate.status === "approved") && !hasOtherPendingGate && !pending && !["done", "terminated"].includes(run?.status);
  const budgetExhausted = Boolean(run?.execution_budget?.limit && run.execution_budget.used >= run.execution_budget.limit);
  const taskLimit = (task: any) => task.effective_limit ?? task.base_limit + (task.approved_extra || 0);
  const exhaustedTasks = (run?.task_budget_usage || []).filter((task: any) => !["done", "cancelled", "skipped"].includes(task.state || "")
    && task.used >= taskLimit(task));
  const uncoveredTasks = exhaustedTasks.filter((task: any) => task.used >= taskLimit(task) + (extraTokens[task.task_code] || 0));
  const openBudget = (codes: string[] = []) => {
    consumeConfirmation();
    setConfirm(false); setBudgetTasks(codes); setBudgetOpen(true);
  };
  function consumeConfirmation() {
    consumedConfirmation.current = confirmationKey;
    setWaitingConfirmation(false);
    if (confirmationRequest && confirmationRequest.runId === run?.id) onConfirmationHandled?.(confirmationRequest);
  }
  const budgetErrorTask = error.match(/^([A-Za-z0-9_-]+) 任务预算不足/)?.[1];
  const errorAlert = error && <Alert type="error" message={error} showIcon
    action={budgetErrorTask ? <Button type="primary" size="large" onClick={() => openBudget([budgetErrorTask])}>
      批准 {budgetErrorTask} 额外任务额度</Button> : undefined} />;
  useEffect(() => {
    if (!confirmationRequest || confirmationRequest.runId !== run?.id) { setWaitingConfirmation(false); return; }
    if (consumedConfirmation.current === confirmationKey || confirmationAlreadyEffective) {
      consumeConfirmation(); setConfirm(false); return;
    }
    if (confirmationRequest.planHash && confirmationRequest.planHash !== run.plan_hash) {
      consumeConfirmation(); setConfirm(false); setError("等待期间计划已改变，请重新审查差异后确认恢复。"); return;
    }
    if (!canStart) {
      setWaitingConfirmation(Boolean(pending));
      if (!pending) setError("当前仍有待确认事项或运行已结束，请先处理后再确认恢复。");
      return;
    }
    setWaitingConfirmation(false);
    setReconcileOld(false); setExtraTokens({}); setError(""); setConfirm(true);
  }, [confirmationRequest?.runId, confirmationRequest?.nonce, confirmationRequest?.planHash, run?.id, run?.plan_hash, Boolean(canStart), Boolean(pending), Boolean(confirmationAlreadyEffective)]);
  if (!run || run.read_only || (!gate && !state)) return null;

  async function start() {
    setBusy(true); setError(""); setReceipt(undefined);
    try {
      const result = await api.startAutomation(run.id, {
        gate_id: gate.id, plan_hash: run.plan_hash, expected_revision: run.revision,
        confirm_local_execution: true,
        resume_failed_tasks: Boolean(resumeAcceptance || run.recoverable_tasks?.length || run.recovery_pending || needsRecoveryAck),
        additional_task_tokens: extraTokens,
        reconcile_obsolete_attempts: reconcileOld,
      });
      consumeConfirmation();
      setReceipt({ runId: run.id, planHash: run.plan_hash, approvedAt: result?.automation?.approved_at, recovery: Boolean(recovering) });
      setConfirm(false);
      onChange();
    } catch (reason) {
      const detail = reason instanceof Error ? reason.message : "自动执行启动失败";
      setError(detail);
      if (detail.includes("任务预算不足")) onChange();
    } finally { setBusy(false); }
  }

  async function stop() {
    setBusy(true); setError("");
    try {
      await api.stopAutomation(run.id);
      consumeConfirmation();
      setReceipt(undefined);
      onChange();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "停止失败");
    } finally { setBusy(false); }
  }

  return <section className="notice project-automation" data-testid="project-automation" aria-label="项目自动执行">
    {run?.id && <ProductVerificationPanel runId={run.id} run={run} preview={effectivePreview} tasks={tasks} />}
    {state && delivery && <NativePreview delivery={delivery} projectId={run.project_id} />}
    {state && !delivery && <div role="status">
      <strong>{deliveryApproved ? "局部返工已批准" : launchBlocked ? "应用启动受阻" : resumeAcceptance ? "开发任务已完成，最终验收受阻" : LABELS[state.status] || state.status}</strong>
      {deliveryApproved ? <p>确认恢复后，将派发补修任务 {deliveryGate.codes.join("、")} 并重新检查交付入口。</p> : resumeAcceptance ? <Alert type="warning" showIcon message={`${tasks.length} 项任务已完成`}
        description={hasOtherPendingGate ? state.error || "请先处理待确认的验收事项。" :
          state.error_type === "ValueError" && state.phase === "accepting" && run.recovery_pending
            ? "最终验收时中断。继续后将核对历史返工记录，必要时在当前代码上复验。无需重新开发。"
            : state.error || "请继续最终验收。"} /> : state.error && <Alert type="error" message={state.error} showIcon />}
      {state.status === "accepting" && state.task_code && <p>正在核对验收记录：{state.task_code}，必要时自动复验。</p>}
      {recovering && !deliveryGate && !resumeAcceptance && !launchBlocked && !localRevisionTasks.length && <p>{hasOtherPendingGate ? "当前执行正在等待人工事项。请先处理待确认关卡，完成后显示恢复入口。"
        : "执行已停止。点击“恢复执行”，核实中断范围后继续；已完成任务、代码和累计消耗保留。"}</p>}
      {canStart && !resumeAcceptance && !launchBlocked && !state.error && !budgetExhausted && gate?.payload?.candidate_id && gate.status === "approved" && <Alert type="success" showIcon
        message="修订计划已批准，可以恢复执行" description="点击下方“恢复执行”，核对范围后提交。" />}
    </div>}
    {(waitingForNewConfirmation || localRevisionTasks.length > 0) && <div role="status" className="automation-revision-wait" data-testid="automation-revision-wait">
      <strong>{waitingForNewConfirmation ? "新计划等待当前执行会话结束后确认" : "存在待处理的局部修订"}</strong>
      <div className="automation-progress-detail">
        {currentTasks.length > 0 && <span>当前任务：{currentTasks.map(task => task.code).join("、")}。</span>}
        {localRevisionTasks.length > 0 && <span>待处理局部修订：{localRevisionTasks.join("、")}。请在“查看局部修订”中核对候选生成、差异与审批状态。</span>}
        <span>{waitingForNewConfirmation ? "当前任务继续执行。会话结束后将打开新计划的确认窗口，届时请核对执行范围。"
          : pending ? "当前任务继续执行；上述局部修订需单独处理，请查看对应的审查进度。"
            : "请先完成待处理的局部修订及审批，之后再确认恢复执行。"}</span>
      </div>
    </div>}
    {((pending && state?.plan_hash === run.plan_hash) || (receipt && receipt.runId === run.id && receipt.planHash === run.plan_hash && receipt.approvedAt !== state?.approved_at)) && <Alert
      type="success" showIcon role="status" data-testid="automation-start-receipt"
      message={pending && state?.plan_hash === run.plan_hash ? (run.recovery_pending || receipt?.recovery ? "恢复确认已生效" : "执行已启动") : receipt?.recovery ? "恢复请求已接收，正在刷新执行状态" : "执行请求已接收，正在刷新执行状态"}
      description={pending && state?.plan_hash === run.plan_hash
        ? state.status === "paused" ? "当前执行已暂停，请解除暂停后继续。" : state.status === "waiting_rework" ? "当前等待返工修复，请查看对应的返工问题。"
          : `${currentTasks.length ? `正在执行或验收：${currentTasks.map(task => task.code).join("、")}。` : `${LABELS[state.status] || state.status}。`}系统将按计划继续推进。`
        : "后端已接受本次确认。是否开始执行、是否仍在等待，请以更新后的执行状态和任务列表为准。"} />}
    {run.execution_budget && <div className="automation-budget-overview">
      <div className="automation-budget-heading"><span>Token 用量</span><span>运行总消耗</span></div>
      <div className="automation-budget-numbers"><strong>{run.execution_budget.used.toLocaleString()}</strong><span> / {run.execution_budget.limit ? run.execution_budget.limit.toLocaleString() : "未设上限"} tokens</span></div>
      {run.execution_budget.limit > 0 && <div className="automation-budget-meter" aria-label={`运行总消耗 ${run.execution_budget.used.toLocaleString()} / ${run.execution_budget.limit.toLocaleString()} tokens`}>
        <span style={{ width: `${Math.min(100, Math.max(0, run.execution_budget.used / run.execution_budget.limit * 100))}%` }} />
      </div>}
      {budgetExhausted && <Alert type="warning" showIcon message="运行总额度不足，请先追加额度，再确认恢复。" />}
      <Button type={budgetExhausted ? "primary" : "default"} size="small" aria-label="额度管理 / 追加额度" icon={<WalletOutlined />} onClick={() => openBudget()}>管理额度</Button>
    </div>}
    {exhaustedTasks.map((task: any) => <div className="automation-task-budget-blocker" key={task.task_code} role="alert">
      <strong>{task.task_code} 任务额度不足，需要人工批准追加</strong>
      <span>已消耗 {task.used.toLocaleString()} / 当前任务上限 {taskLimit(task).toLocaleString()} tokens。总预算与任务额度分别控制。</span>
      <Button type="primary" size="large" aria-label={`批准 ${task.task_code} 额外任务额度`} onClick={() => openBudget([task.task_code])}>
        批准 {task.task_code} 额外任务额度</Button>
    </div>)}
    {canStart && <Button type="primary" size="large" icon={<PlayCircleOutlined />} disabled={busy || !run.plan_hash || budgetExhausted}
      aria-label={startLabel}
      onClick={() => { setReconcileOld(false); setExtraTokens({}); setError(""); setConfirm(true); }}>
      {startLabel}
    </Button>}
    {pending && <Button icon={<StopOutlined />} aria-label="停止自动执行" disabled={busy} onClick={() => void stop()}>停止</Button>}
    {!confirm && errorAlert}
    {!budgetOpen && <Modal title={resumeAcceptance ? "确认继续最终验收" : recovering ? "确认恢复执行" : "批准并自动执行"} open={confirm} onCancel={() => { if (!busy) { consumeConfirmation(); setConfirm(false); } }} centered width={760}
      onOk={() => void start()} okText={resumeAcceptance ? "确认并验收" : recovering ? "确认并恢复" : "批准并开始"} cancelText="取消" confirmLoading={busy}
      styles={{ body: { maxHeight: "calc(100dvh - 240px)", overflowY: "auto" } }}
      okButtonProps={{ disabled: (needsRecoveryAck && !reconcileOld) || uncoveredTasks.length > 0, size: "large", style: { minHeight: 44, minWidth: 150, fontWeight: 600 } }}
      cancelButtonProps={{ "aria-label": "取消", disabled: busy, size: "large", style: { minHeight: 44 } }}>
      {resumeAcceptance ? <Alert type="info" showIcon message="保留已完成任务和历史消耗"
        description="确认后核对历史验收记录，在本机运行必要的复验与整体验收，通过后按原计划自动批准验收并启动应用。不会重新派发开发任务。" />
        : <><p>授权当前计划的模型调用、环境配置、Bot 任务执行、通过后的自动验收与应用启动。</p>
          <Alert type="info" showIcon message="确认后会显示处理结果"
            description="后端接收后会显示明确回执。任务按依赖关系和允许写入范围调度；仍受阻的任务需先处理，计划已批准不代表任务已经开始执行。" /></>}
      {Boolean(run.recoverable_tasks?.length) && <p>本次将按已批准计划重新排队失败任务，并复验原失败检查点；已完成产物、历史尝试和累计消耗保留。</p>}
      {run.execution_budget && <p>已消耗 {run.execution_budget.used.toLocaleString()} / {run.execution_budget.limit.toLocaleString()} tokens；本次不会清零消耗或扩大运行总预算。</p>}
      {uncoveredTasks.length > 0 && <Alert type="warning" showIcon message={`${uncoveredTasks.map((task: any) => task.task_code).join("、")} 任务额度不足`}
        description="可在下方填写足够的额外任务额度，随恢复一并确认；也可先打开单独的额度审批入口。"
        action={<Button type="primary" onClick={() => openBudget(uncoveredTasks.map((task: any) => task.task_code))}>先批准任务额度</Button>} />}
      {needsRecoveryAck && <div className={`automation-confirmation-check${reconcileOld ? " is-checked" : ""}`}>
        <Checkbox aria-label="确认核实中断任务" checked={reconcileOld} disabled={busy} onChange={(event) => setReconcileOld(event.target.checked)}>
          <strong>确认核实中断任务（必选）</strong>
          <span className="automation-confirmation-detail">我已确认上次执行中断，核实以下任务的未结束尝试并按已批准计划处理：{run.reconciliation_tasks?.join("、") || "本轮未完成任务"}。已有有效完成结果保留，其余任务重试；中断证据不计为通过。</span>
        </Checkbox>
        <div className="automation-confirmation-help">{reconcileOld ? "已确认，可以点击“确认并恢复”。" : "请点击方框或整段说明完成勾选，再确认恢复。"}</div>
      </div>}
      {(run.task_budget_usage || []).filter((task: any) => !task.state || ["failed", "needs_human"].includes(task.state))
        .map((task: { task_code: string; used: number; base_limit: number; approved_extra?: number; effective_limit?: number }) => <div key={task.task_code} className="automation-budget-card">
        {task.task_code} 已消耗 {task.used.toLocaleString()} tokens，基础上限 {task.base_limit.toLocaleString()}。
        {Boolean(task.approved_extra) && <span> 已批准额外 {task.approved_extra!.toLocaleString()}，当前任务额度 {task.effective_limit!.toLocaleString()}；留零不会重复增加。</span>}
        本次额外任务额度（选填，未达到任务上限时留 0）：
        <InputNumber size="large" min={0} step={100000} aria-label={`${task.task_code} 额外任务预算`} disabled={busy} style={{ width: 220 }}
          value={extraTokens[task.task_code] || 0}
          onChange={(value) => setExtraTokens((current) => ({ ...current, [task.task_code]: Math.max(0, Number(value) || 0) }))} />
        <span className="hint">运行总预算仍生效；留零不会自动提高额度。</span>
      </div>)}
      <p>现有环境规划 Agent 可安装项目依赖，并在任务已批准的写入范围内修复依赖清单；不授予任意终端或系统管理员权限。</p>
      <p>代码及依赖脚本会在本机运行，这不是安全沙箱。仅对可信项目批准；缺少密钥、工具链或任务受阻时会停止。</p>
      {errorAlert}
    </Modal>}
    {budgetOpen && <RunBudgetDialog key={`${run.id}:${budgetTasks.join(",")}`} run={run} initialTaskCodes={budgetTasks}
      onClose={() => setBudgetOpen(false)} onChange={() => { setError(""); onChange(); }} />}
  </section>;
}
