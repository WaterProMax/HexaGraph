import type { PlanSchedule } from "../api/types";

interface RuntimeTask {
  code?: string;
  state?: string;
  /** Present on some callers; the chart only draws tasks that also exist on the plan schedule. */
  title?: string;
}

interface Props {
  schedule?: PlanSchedule | null;
  tasks?: RuntimeTask[];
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

function axisTicks(span: number): number[] {
  if (span <= 12) return Array.from({ length: span + 1 }, (_, i) => i);
  const step = Math.max(1, Math.round(span / 8));
  const values: number[] = [];
  for (let n = 0; n < span; n += step) values.push(n);
  if (values[values.length - 1] !== span) values.push(span);
  return values;
}

export default function TaskGanttChart({ schedule, tasks, onSelect }: Props) {
  const cards = schedule?.tasks || [];
  const span = Number(schedule?.span) || 0;
  const byCode = new Map((tasks || []).map((task) => [task.code, task]));
  const ticks = axisTicks(span);
  const criticalCount = cards.filter((card) => card.on_critical_path).length;

  if (!cards.length || span <= 0) {
    return (
      <div className="well muted" style={{ padding: 14 }} data-testid="task-gantt">
        尚未生成任务计划。设计确认后才会调用任务分解。
      </div>
    );
  }

  return (
    <section className="task-gantt surface" data-testid="task-gantt">
      <div className="section-title">
        <span>关键路径</span>
        <span className="task-gantt-legend hint">
          <span className="task-gantt-swatch is-critical" />
          关键路径
          <span className="task-gantt-swatch" />
          计划工期
          <span className="task-gantt-swatch is-slack" />
          浮时
          <span className="task-gantt-swatch is-late" />
          最晚窗口
        </span>
        <span className="hint">
          {cards.length} 项 · 关键路径 {criticalCount} · 跨度 {span} 点 · 只读
        </span>
      </div>
      <div className="task-gantt-scroll">
        <div className="task-gantt-codes">
          <div className="task-gantt-axis-spacer">任务</div>
          {cards.map((card) => {
            const state = byCode.get(card.code)?.state ?? "pending";
            return (
              <button
                type="button"
                className="task-gantt-meta"
                key={card.code}
                data-state={state}
                title={`${card.code} ${card.title}`}
                onClick={() => onSelect?.(card.code)}
              >
                <span className="mono">{card.code}</span>
                <span className="task-gantt-state">{STATE_LABEL[state] || state}</span>
                <span className="task-gantt-title">{card.title}</span>
              </button>
            );
          })}
        </div>
        <div className="task-gantt-hscroll">
          <div className="task-gantt-inner" style={{ minWidth: "100%" }}>
            <div className="task-gantt-axis-track" aria-hidden="true">
              {ticks.map((tick) => (
                <span key={tick} className="task-gantt-tick" style={{ left: `${(tick / span) * 100}%` }}>
                  {tick}
                </span>
              ))}
            </div>
            {cards.map((card) => {
              const state = byCode.get(card.code)?.state ?? "pending";
              const showFloat = card.slack > 0 && !card.on_critical_path && card.ls > card.ef;
              return (
                <div className="task-gantt-track" key={card.code} data-state={state}>
                  {ticks.map((tick) => (
                    <span
                      key={`${card.code}-grid-${tick}`}
                      className="task-gantt-grid"
                      style={{ left: `${(tick / span) * 100}%` }}
                    />
                  ))}
                  {showFloat && (
                    <span
                      className="task-gantt-float"
                      data-testid={`task-gantt-float-${card.code}`}
                      style={{
                        left: `${(card.ef / span) * 100}%`,
                        width: `${((card.ls - card.ef) / span) * 100}%`,
                      }}
                      title={`浮时走廊 ${card.slack} 点`}
                    />
                  )}
                  {card.slack > 0 && !card.on_critical_path && (
                    <span
                      className="task-gantt-slack"
                      data-testid={`task-gantt-slack-${card.code}`}
                      style={{
                        left: `${(card.ef / span) * 100}%`,
                        width: `${(card.slack / span) * 100}%`,
                      }}
                      title={`浮时 ${card.slack} 点`}
                    />
                  )}
                  {showFloat && (
                    <span
                      className="task-gantt-late"
                      data-testid={`task-gantt-late-${card.code}`}
                      style={{
                        left: `${(card.ls / span) * 100}%`,
                        width: `${(card.points / span) * 100}%`,
                      }}
                      title={`最晚 ${card.ls}–${card.lf} 点`}
                    />
                  )}
                  <button
                    type="button"
                    className="task-gantt-bar"
                    data-testid={`task-gantt-bar-${card.code}`}
                    data-critical={card.on_critical_path ? "true" : "false"}
                    data-state={state}
                    style={{
                      left: `${(card.es / span) * 100}%`,
                      width: `${(card.points / span) * 100}%`,
                    }}
                    title={`${card.code} ${card.title} · ${card.points} 点`}
                    aria-label={`${card.code} ${card.title}`}
                    onClick={() => onSelect?.(card.code)}
                  />
                </div>
              );
            })}
          </div>
        </div>
        <div className="task-gantt-ranges">
          <div className="task-gantt-axis-end muted">点数</div>
          {cards.map((card) => (
            <span className="task-gantt-range mono" data-testid={`task-gantt-range-${card.code}`} key={card.code}>
              [{card.es}..{card.ef}] S={card.slack}点
            </span>
          ))}
        </div>
      </div>
    </section>
  );
}
