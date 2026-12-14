export const AUTOMATION_ACTIVE = new Set(["preparing", "executing", "accepting", "starting", "paused", "waiting_rework"]);
export type ExecutionTask = { code: string; state: string };

export function revisionExecutionFeedback(run: any, tasks: ExecutionTask[] = [], affected: string[] = []) {
  if (!run) return null;
  const running = tasks.filter(task => ["running", "verifying"].includes(task.state));
  const affectedRunning = running.filter(task => affected.includes(task.code));
  const affectedTasks = tasks.filter(task => affected.includes(task.code));
  if (affectedRunning.length) return { type: "success" as const, title: "修订任务已进入执行或验收", button: "修订任务正在执行", canContinue: false,
    detail: `当前任务：${affectedRunning.map(task => task.code).join("、")}。无需重复恢复，请查看任务进度。` };
  if (affected.length && affectedTasks.length === affected.length && affectedTasks.every(task => task.state === "done"))
    return { type: "success" as const, title: "修订任务已完成", button: "修订任务已完成", canContinue: false, detail: "当前任务结果已完成，无需重复恢复。" };
  if (running.length || AUTOMATION_ACTIVE.has(run.automation?.status)) return { type: "info" as const,
    title: running.length ? `等待当前 ${running.length} 项任务执行或验收完成` : "当前执行会话尚未结束",
    button: "等待当前执行结束", canContinue: false,
    detail: `${running.length ? `当前任务：${running.map(task => task.code).join("、")}。` : ""}当前任务继续处理。${run.automation?.status === "paused" ? "请先解除暂停或停止当前会话。" : "本批收尾后，根据最新状态处理待确认事项，再确认恢复修订任务。"}此处尚未提交新的恢复请求，无需重复点击。` };
  if (["done", "terminated"].includes(run.status)) return { type: "info" as const, title: "运行已结束", button: "运行已结束", canContinue: false, detail: "当前运行不能再次恢复。" };
  const pendingGates = (run.gates || []).filter((gate: any) => gate.status === "pending");
  if (pendingGates.length) return { type: "warning" as const, title: "仍有待处理的修订或人工事项", button: "先处理待确认事项", canContinue: false,
    detail: `待处理：${pendingGates.map((gate: any) => `${gate.payload?.task ? `${gate.payload.task} ` : ""}${gate.kind}`).join("、")}。请先处理这些事项，再确认恢复；本次尚未提交恢复请求。` };
  return { type: "info" as const, title: "等待确认恢复执行", button: "下一步：确认恢复执行", canContinue: true,
    detail: "计划审批已完成，尚未恢复修订任务。请核对执行范围并单独确认恢复；已完成结果和历史记录保留。" };
}
