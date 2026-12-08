import { useState } from "react";
import { ArrowRightOutlined, SearchOutlined } from "@ant-design/icons";
import { taskWaitReason } from "../taskWaitReason";

interface Props {
  plan: any;
  tasks: any[];
  provenance?: any;
  onSelect?: (code: string) => void;
}

const STATE_LABEL: Record<string, string> = {
  pending: "待开始",
  ready: "可调度",
  running: "执行中",
  verifying: "验证中",
  done: "已完成",
  failed: "失败",
  needs_human: "需要人工",
  blocked: "已阻塞",
  skipped: "已跳过",
  cancelled: "已取消",
  stale: "计划已变更",
};

function waitReason(card: any, runtime: any, byCode: Map<string, any>): string {
  if (!runtime) return "等待确认任务计划";
  if (runtime.state === "needs_human") return runtime.last_error || "需要人工裁决";
  return taskWaitReason(runtime, { dependsOn: card?.depends_on || [] }, byCode);
}

export default function TaskPlanPreview({ plan, tasks, provenance, onSelect }: Props) {
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const cards: any[] = plan?.tasks || [];
  const byCode = new Map<string, any>((tasks || []).map((t: any) => [t.code, t]));
  const done = cards.filter((c) => byCode.get(c.code)?.state === "done").length;
  const total = cards.length;
  const attentionStates = ["failed", "needs_human", "blocked", "stale"];
  const visible = cards.filter((card) => {
    const state = byCode.get(card.code)?.state ?? "pending";
    const matchesState = filter === "all" || (filter === "attention" ? attentionStates.includes(state) : filter === "running" ? ["ready", "running", "verifying"].includes(state) : state === "done");
    return matchesState && `${card.code} ${card.title} ${card.role || ""}`.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase());
  });

  if (!plan) {
    return (
      <div className="well muted" style={{ padding: 14 }} data-testid="task-plan-preview">
        尚未生成任务计划。设计确认后才会调用任务分解。
      </div>
    );
  }

  return (
    <div className="task-plan-preview" data-testid="task-plan-preview">
      <div className="task-plan-heading">
        <div><span className="liquid-eyebrow">TASK PLAN</span><h2>任务计划</h2></div>
        <div className="task-plan-progress"><strong>{done}<span> / {total}</span></strong><span>已完成 · 容量 {plan.capacity || 40} 点</span></div>
      </div>
      <div className="task-plan-meter" role="progressbar" aria-label="任务计划完成度" aria-valuemin={0} aria-valuemax={total || 1} aria-valuenow={done}><span style={{ width: `${total ? done * 100 / total : 0}%` }} /></div>
      {provenance?.generation_label && <p className="task-plan-provenance">{provenance.generation_label}</p>}
      {provenance?.execution_label && (
        <div className="notice" style={{ marginBottom: 8 }}>
          <span>任务执行方式：{provenance.execution_label}</span>
        </div>
      )}
      {total === 0 && <div className="well muted" style={{ padding: 12 }}>任务图为空，不能开始执行</div>}
      {total > 0 && <div className="task-plan-tools">
        <label className="assignment-search"><SearchOutlined aria-hidden /><input aria-label="搜索任务计划" placeholder="搜索任务编号、标题或角色" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
        <select aria-label="筛选任务状态" value={filter} onChange={(event) => setFilter(event.target.value)}>
          <option value="all">全部状态</option><option value="running">进行中 / 就绪</option><option value="attention">需要处理</option><option value="done">已完成</option>
        </select>
        <span className="task-plan-visible-count">{visible.length} 项</span>
      </div>}
      <div className="task-plan-list">
        {visible.map((card: any) => {
          const runtime = byCode.get(card.code);
          const state = runtime?.state ?? "pending";
          const reason = waitReason(card, runtime, byCode);
          return (
            <article
              key={card.code}
              className="task-plan-card"
              data-state={state}
            >
              <div className="task-plan-row">
                <span className={`dot ${state === "done" ? "completed" : ["ready", "running", "verifying"].includes(state) ? "in_progress" : ["pending", "skipped", "cancelled", "stale"].includes(state) ? "pending" : "error"}`} />
                <div className="task-plan-main">
                  <button type="button" className="task-plan-select" onClick={() => onSelect?.(card.code)}>
                  <span className="code">{card.code}</span>
                  <span className="task-plan-title">{card.title}</span><ArrowRightOutlined className="task-plan-open" aria-hidden />
                  </button>
                  <div className="task-plan-meta"><span>{card.role || "未标注角色"}</span><span>依赖 {(card.depends_on || []).join("、") || "无"}</span><span title={(card.outputs?.length ? card.outputs : card.write_set || []).join("、")}>交付物 {(card.outputs?.length ? card.outputs : card.write_set || []).join("、") || "-"}</span></div>
                </div>
                <span className="row-state">{STATE_LABEL[state] || state}</span>
              </div>
              {reason && <p className="task-plan-reason">{state === "failed" ? "失败原因" : "当前状态"} · {reason}</p>}
              <details className="task-plan-details"><summary>执行与验收 <span>{(card.acceptance || []).length} 条验收条件</span></summary>
                <dl><div><dt>来源</dt><dd>{(card.sources || []).join("、") || "未标注"}</dd></div>
                <div><dt>交付物</dt><dd>{(card.outputs?.length ? card.outputs : card.write_set || []).join("、") || "未声明"}</dd></div>
                <div><dt>验收命令</dt><dd>{(card.acceptance || []).length ? (card.acceptance || []).map((a: any) => (a.cmd || []).join(" ")).join("；") : "未提供验收条件"}</dd></div></dl>
              </details>
            </article>
          );
        })}
      </div>
      {total > 0 && visible.length === 0 && <p className="task-plan-empty" role="status">没有匹配的任务，请调整关键词或状态。</p>}
    </div>
  );
}
