import type { DesignStatus } from "./DiscussionDesign";
import type { DiscussionStage, SynthesisStage } from "./deriveStage";

export type { DiscussionStage };

const STEPS = ["想法", "范围", "独立方案", "互评", "Leader 审核", "你的审批", "设计规格", "任务拆解"] as const;

const STAGE_STEP: Record<Exclude<DiscussionStage, "terminated">, number> = {
  idea: 0,
  scope: 1,
  independent: 2,
  revise: 2,
  review: 3,
  leader: 4,
  approval: 5,
  design: 6,
  approved: 7,
};

export type StageBarProps = {
  stage: DiscussionStage;
  /** Current session round, used for the subtitle on the independent / revise / review steps. */
  round?: number;
  /** Sub-state of the Leader synthesis / lint / post-review gate. */
  synthesisStage?: SynthesisStage | null;
  planReady?: boolean;
  planFailed?: boolean;
  designStatus?: DesignStatus;
};

const SYNTHESIS_NOTE: Record<SynthesisStage, string> = {
  synthesizing: "Leader 综合中",
  post_review: "终稿独立评审中",
  lint_blocked: "Linter 拦截，待人工核查",
  post_review_blocked: "终稿评审未通过，待人工核查",
  ready_for_human: "质量门已通过，待你审批",
};

function stageSubtitle(stage: DiscussionStage, round: number): string | null {
  switch (stage) {
    case "independent":
      return `第 ${round} 轮 · 独立方案`;
    case "revise":
      return `第 ${round} 轮 · 修改方案`;
    case "review":
      return `第 ${round} 轮 · 互评`;
    case "scope":
      return "检查来源、边界与完成条件";
    default:
      return null;
  }
}

/**
 * Discussion progress bar. `deriveStage` decides the stage; this component only
 * maps it to the eight fixed steps and marks done / current / terminated.
 */
export function StageBar({ stage, round, synthesisStage = null, planReady = false, planFailed = false, designStatus }: StageBarProps) {
  const terminated = stage === "terminated";
  const currentIndex = terminated ? -1 : STAGE_STEP[stage];
  const lastIndex = STEPS.length - 1;
  const subtitle = stageSubtitle(stage, round ?? 1);

  return (
    <div
      className={`disc-stage-bar${terminated ? " is-terminated" : ""}`}
      data-testid="disc-stage-bar"
      data-stage={stage}
    >
      <h2 className="disc-stage-heading">讨论进度</h2>
      <ol className="disc-stage-list" aria-label="讨论流程">
        {STEPS.map((label, index) => {
          const lastStep = stage === "approved" && index === lastIndex;
          const designFailed = stage === "design" && index === 6 && designStatus === "failed";
          const designBlocked = stage === "design" && index === 6 && designStatus === "blocked";
          const done = index < currentIndex || (lastStep && planReady);
          const current = index === currentIndex && !done && !designFailed && !designBlocked;
          const waiting = lastStep && !planReady;
          const state = designFailed ? "failed" : designBlocked ? "blocked" : done ? "done" : current ? "current" : "pending";
          const designNote = designFailed
            ? "生成失败，可重试"
            : designBlocked
              ? "评审需要处理"
              : designStatus === "awaiting_confirmation"
                ? "等待你确认"
                : designStatus === "approving"
                  ? "已确认，正在拆解任务"
                : designStatus === "unknown"
                  ? "正在读取状态"
                  : "正在生成与评审";
          return (
            <li
              key={label}
              className={`disc-stage-step is-${state}`}
              data-status={state}
              aria-current={current ? "step" : undefined}
              title={done ? `${label}（已完成）` : designFailed ? `${label}（生成失败）` : label}
            >
              <span className="disc-stage-mark" aria-hidden="true">
                {done ? "✓" : designFailed || designBlocked ? "!" : index + 1}
              </span>
              <span className="disc-stage-label">{label}</span>
              {current && subtitle && (
                <span className="disc-stage-subtitle" data-testid="disc-stage-subtitle">
                  {subtitle}
                </span>
              )}
              {stage === "design" && index === 6 && (current || designFailed || designBlocked) && (
                <span className="disc-stage-note">{designNote}</span>
              )}
              {stage === "leader" && index === 4 && synthesisStage && (
                <span
                  className={`disc-stage-note ${
                    synthesisStage === "lint_blocked" ||
                    synthesisStage === "post_review_blocked"
                      ? "is-warn"
                      : ""
                  }`}
                  data-testid="disc-synthesis-stage"
                >
                  {SYNTHESIS_NOTE[synthesisStage]}
                </span>
              )}
              {waiting && <span className="disc-stage-note">{planFailed ? "计划未就绪，需处理" : "生成任务与依赖"}</span>}
            </li>
          );
        })}
      </ol>
      {terminated && (
        <p className="disc-stage-terminated" role="status">
          讨论已终止
        </p>
      )}
    </div>
  );
}

export default StageBar;
