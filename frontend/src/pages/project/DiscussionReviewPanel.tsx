import type { BotInstance, ReviewBallot } from "../../api/types";
import { BotAvatar } from "../../components/BotAvatar";

export type DiscussionReviewPanelProps = {
  ballots: ReviewBallot[];
  dissentItems: string[];
  /** Optional bot directory so reviewer ids render as avatar + display name. */
  bots?: BotInstance[];
};

const GATE_LABELS: Record<string, string> = {
  coverage: "覆盖",
  conflicts_closed_or_recorded: "冲突已关闭或记录",
  evidence_complete: "证据完整",
};

const DIMENSION_LABELS: Record<string, string> = {
  value: "用户价值", feasibility: "可行性", testability: "可测性", clarity: "清晰度",
  coverage: "覆盖说明", evidence: "证据说明",
};

export function DiscussionReviewPanel({ ballots, dissentItems, bots = [] }: DiscussionReviewPanelProps) {
  const botById = new Map(bots.map((bot) => [bot.bot_id, bot]));
  const proposalNumbers = new Map<string, number>();
  ballots.forEach((ballot) => {
    if (!proposalNumbers.has(ballot.proposal_id)) proposalNumbers.set(ballot.proposal_id, proposalNumbers.size + 1);
  });
  return (
    <div className="surface review-panel" data-testid="discussion-review-panel">
      <header className="review-panel-heading">
        <h2>讨论互评 <span>{ballots.length} 条记录</span></h2>
        <p>结论只由硬门槛、异议与轮次决定；分数仅作记录</p>
      </header>

      {ballots.length === 0 && <p className="muted">还没有评审票。</p>}
      <div className="review-records">
        {ballots.map((ballot) => {
          const reviewer = botById.get(ballot.reviewer_bot_id);
          const name = reviewer?.display_name || (ballot.reviewer_bot_id.length > 16 ? `${ballot.reviewer_bot_id.slice(0, 8)}…` : ballot.reviewer_bot_id);
          const failed = Object.values(ballot.hard_gate_results).filter((passed) => !passed).length;
          const gateCount = Object.keys(ballot.hard_gate_results).length;
          return (
            <article className="review-ballot" key={`${ballot.reviewer_bot_id}-${ballot.proposal_id}`}>
              <header className="review-ballot-head">
                {reviewer && <BotAvatar bot={reviewer} size={30} />}
                <div className="review-identity"><strong className="review-reviewer" title={ballot.reviewer_bot_id}>{name}</strong><span>评审 · 方案 {String(proposalNumbers.get(ballot.proposal_id)).padStart(2, "0")}</span></div>
                <span className="review-verdict" data-tone={failed ? "attention" : gateCount ? "passed" : "pending"}>{failed ? `${failed} 项门槛未通过` : gateCount ? "门槛均通过" : "尚无门槛记录"}</span>
              </header>
              <ul className="review-gates">
                {Object.entries(ballot.hard_gate_results).map(([gate, passed]) => (
                  <li key={gate} className={passed ? "gate-pass" : "gate-fail"}>
                    <span aria-hidden>{passed ? "✓" : "!"}</span><span>{GATE_LABELS[gate] || gate}</span><strong>{passed ? "通过" : "未通过"}</strong>
                  </li>
                ))}
              </ul>
              {ballot.dissent_items.length > 0 && (
                <div className="review-dissent"><strong>评审异议 · {ballot.dissent_items.length} 项</strong><ul>{ballot.dissent_items.map((item, index) => <li key={index}>{item}</li>)}</ul></div>
              )}
              <details className="review-evidence">
                <summary>评审依据<span>{Object.keys(ballot.score_justification).length} 个维度 · 查看详情</span></summary>
                <dl className="review-justification">
                  {Object.entries(ballot.score_justification).map(([dimension, reason]) => (
                    <div key={dimension}><dt>{DIMENSION_LABELS[dimension] || dimension}<code>{dimension}</code></dt><dd>{reason}</dd></div>
                  ))}
                </dl>
                <div className="review-reference"><span>方案 ID</span><code>{ballot.proposal_id}</code><span>评审人 ID</span><code>{ballot.reviewer_bot_id}</code></div>
              </details>
            </article>
          );
        })}
      </div>

      <div className="section-title review-retained-heading">
        <span>保留异议</span>
        <span className="hint mono">{dissentItems.length}</span>
      </div>
      {dissentItems.length === 0 ? (
        <p className="muted">当前没有保留异议。</p>
      ) : (
        <ul className="dissent-list">
          {dissentItems.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default DiscussionReviewPanel;
