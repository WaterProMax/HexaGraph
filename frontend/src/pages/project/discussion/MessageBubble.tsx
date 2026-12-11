import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import type {
  BotInstance,
  DiscussionMessage,
  DiscussionSession,
  DiscussionTimelineItem,
} from "../../../api/types";
import { BotAvatar } from "../../../components/BotAvatar";

export type MessageBubbleProps = {
  item: DiscussionTimelineItem;
  bots: BotInstance[];
  session: DiscussionSession | null;
  loadProposalBody: (proposalId: string) => Promise<string>;
};

type AvatarBot = Pick<BotInstance, "bot_id" | "display_name" | "role_template" | "status">;

const DIMENSIONS = [
  ["value", "用户价值"],
  ["feasibility", "可行性"],
  ["testability", "可测性"],
  ["clarity", "清晰度"],
] as const;

const HARD_GATES = [
  ["coverage", "覆盖"],
  ["conflicts_closed_or_recorded", "冲突已关闭或记录"],
  ["evidence_complete", "证据完整"],
] as const;

const LEADER_ACTIONS: Record<string, string> = {
  synthesize: "综合",
  accept: "接受",
  request_revision: "要求再改",
  submit: "提交审批",
};

const SYSTEM_EVENT_LABELS: Record<string, string> = {
  bot_failed: "Bot 调用失败",
  bot_skipped: "已跳过 Bot",
  paused: "已暂停",
  resumed: "已继续",
  terminated: "已终止",
  budget_exhausted: "已用尽预算",
  supplement_user: "你补充",
  supplement_conductor: "协调结果",
  dimension_coverage_warning: "主责维度告警",
  two_bot_advisory_mode: "2 人参考模式",
  bot_degraded_quorum: "Quorum 降级",
  leader_lint_retry: "Linter 复检",
  leader_lint_failed: "Linter 拦截",
  leader_feature_dedup_retry: "功能去重",
  post_synthesis_review: "终稿独立评审",
};

/**
 * A proposal stays sealed until its own round is closed. During the blind first
 * round and an open revision round only the current round is sealed; proposals
 * from earlier rounds are already revealed by the time the next round starts.
 */
export function isProposalSealed(
  session: DiscussionSession | null,
  proposalRound: number,
): boolean {
  if (!session) return false;
  if (session.status !== "round1_independent" && session.status !== "round_n_revise") {
    return false;
  }
  return proposalRound === session.current_round;
}

export function resolveBubbleBot(bots: BotInstance[], botId: string | null | undefined): AvatarBot {
  const found = botId ? bots.find((bot) => bot.bot_id === botId) : undefined;
  if (found) return found;
  const fallbackId = botId || "unknown";
  return {
    bot_id: fallbackId,
    display_name: botId || "未知成员",
    role_template: "未知角色",
    status: "active",
  };
}

function readString(payload: Record<string, any>, key: string): string {
  const value = payload?.[key];
  return typeof value === "string" ? value : "";
}

function sumScores(scores: Record<string, unknown>): number {
  return Object.values(scores ?? {}).reduce<number>(
    (total, value) => total + (typeof value === "number" ? value : 0),
    0,
  );
}

function Divider({ text }: { text: string }) {
  return (
    <div className="disc-divider" role="separator" data-testid="disc-divider">
      <span className="disc-divider-text">{text}</span>
    </div>
  );
}

function SystemBubble({ message }: { message: DiscussionMessage }) {
  const event = readString(message.payload, "event");
  const label = SYSTEM_EVENT_LABELS[event] || "";
  const instruction = readString(message.payload, "instruction");
  const conductorLabel = readString(message.payload, "label");
  const text =
    event === "supplement_conductor"
      ? `${conductorLabel || "已收到补充"}${instruction ? `：${instruction}` : ""}`
      : readString(message.payload, "text") || label || "系统提示";
  const rawMissing = message.payload?.missing;
  const labels = (message.payload?.labels ?? {}) as Record<string, string>;
  const missing = Array.isArray(rawMissing)
    ? rawMissing.map((item) => labels[String(item)] || String(item))
    : [];
  const lintIssues =
    event === "leader_lint_failed" && Array.isArray(message.payload?.lint_report?.issues)
      ? (message.payload.lint_report.issues as Array<Record<string, unknown>>)
          .filter((issue) => issue.severity === "error")
          .slice(0, 3)
      : [];
  return (
    <div className="disc-system" data-testid="disc-bubble-system" data-event={event || undefined}>
      {label && (
        <span className={`disc-tag ${event === "bot_failed" || event === "leader_lint_failed" ? "is-over" : "is-muted"}`}>
          {label}
        </span>
      )}
      <span className="disc-system-text">{text}</span>
      {missing.length > 0 && (
        <span className="disc-dimension-missing" data-testid="disc-dimension-missing">
          {missing.map((item) => (
            <span className="disc-tag is-warn" key={item}>
              缺 {item}
            </span>
          ))}
        </span>
      )}
      {lintIssues.length > 0 && (
        <ul className="disc-lint-issues" data-testid="disc-lint-issues">
          {lintIssues.map((issue, index) => (
            <li key={`${String(issue.code)}-${index}`}>
              {String(issue.code)} · {String(issue.section)}：{String(issue.message)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ProposalBubble({
  message,
  bot,
  session,
  loadProposalBody,
}: {
  message: DiscussionMessage;
  bot: AvatarBot;
  session: DiscussionSession | null;
  loadProposalBody: (proposalId: string) => Promise<string>;
}) {
  const proposalId = readString(message.payload, "proposal_id");
  const payloadRound = Number(message.payload?.round);
  const round = Number.isFinite(payloadRound) && payloadRound > 0 ? payloadRound : message.round || 1;
  const chars = typeof message.payload?.chars === "number" ? message.payload.chars : null;
  const truncated = message.payload?.truncated === true;
  const stale = message.payload?.stale === true;
  const sealed = isProposalSealed(session, round);

  const [open, setOpen] = useState(false);
  const [body, setBody] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);

  const dialogId = `disc-proposal-dialog-${message.session_id}-${message.seq}`;
  const titleId = `${dialogId}-title`;

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open]);

  async function load() {
    if (!proposalId) return;
    setLoading(true);
    setFailed(false);
    try {
      const text = await loadProposalBody(proposalId);
      setBody(typeof text === "string" ? text : "");
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }

  function openDialog() {
    if (!proposalId) return;
    setOpen(true);
    if (body === null && !loading && !failed) void load();
  }

  return (
    <article
      className="disc-bubble disc-bubble-proposal"
      data-testid="disc-bubble-proposal"
      data-proposal-id={proposalId || undefined}
    >
      <BotAvatar bot={bot} size={32} className="disc-avatar" />
      <div className="disc-bubble-body">
        <header className="disc-bubble-head">
          <span className="disc-bubble-author">{bot.display_name}</span>
          <span className="disc-bubble-meta">提交了方案 · 第 {round} 轮</span>
        </header>
        <div className="disc-bubble-meta-row">
          {chars !== null && <span className="disc-bubble-meta">{chars} 字</span>}
          {truncated && (
            <span className="disc-badge is-warn" title="方案正文超过长度上限，已截断">
              已截断
            </span>
          )}
          {stale && (
            <span className="disc-badge is-warn" title="用户补充后该方案已过期，不参与互评">
              已过期
            </span>
          )}
        </div>
        {sealed ? (
          <p className="disc-bubble-note">已提交方案（内容已封存）</p>
        ) : (
          <div className="disc-proposal">
            <button
              type="button"
              className="disc-btn disc-btn-quiet"
              aria-haspopup="dialog"
              aria-expanded={open}
              aria-controls={dialogId}
              onClick={openDialog}
              disabled={!proposalId}
            >
              展开方案
            </button>
            {open && (
              <div
                className="disc-dialog-mask"
                data-testid="disc-proposal-mask"
                onClick={(event) => {
                  if (event.target === event.currentTarget) setOpen(false);
                }}
              >
                <div
                  className="disc-dialog disc-proposal-dialog"
                  id={dialogId}
                  role="dialog"
                  aria-modal="true"
                  aria-labelledby={titleId}
                  data-testid="disc-proposal-dialog"
                  onClick={(event) => event.stopPropagation()}
                >
                  <header className="disc-dialog-head">
                    <h2 id={titleId}>
                      {bot.display_name} 的方案 · 第 {round} 轮
                    </h2>
                    <button
                      type="button"
                      className="disc-dialog-close"
                      aria-label="关闭"
                      onClick={() => setOpen(false)}
                    >
                      ×
                    </button>
                  </header>
                  <div className="disc-proposal-dialog-body">
                    {loading && (
                      <p className="disc-proposal-dialog-state" role="status">
                        正在加载方案…
                      </p>
                    )}
                    {!loading && failed && (
                      <button type="button" className="disc-btn disc-btn-quiet" onClick={() => void load()}>
                        正文加载失败，重试
                      </button>
                    )}
                    {!loading && !failed && body !== null && (
                      <div className="disc-dialog-body disc-proposal-modal-text" tabIndex={0} aria-label="方案正文">
                        <ReactMarkdown>{body}</ReactMarkdown>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    </article>
  );
}

function ReviewBubble({ message, bots }: { message: DiscussionMessage; bots: BotInstance[] }) {
  const reviewerId = readString(message.payload, "reviewer_bot_id") || message.bot_id || "";
  const reviewer = resolveBubbleBot(bots, reviewerId);
  const proposalId = readString(message.payload, "proposal_id");
  const scores = (message.payload?.scores ?? {}) as Record<string, unknown>;
  const gates = (message.payload?.hard_gate_results ?? {}) as Record<string, unknown>;
  const total =
    typeof message.payload?.total === "number" ? message.payload.total : sumScores(scores);
  const summary = readString(message.payload, "summary");

  return (
    <article className="disc-bubble disc-bubble-review" data-testid="disc-bubble-review">
      <BotAvatar bot={reviewer} size={32} className="disc-avatar" />
      <div className="disc-bubble-body">
        <header className="disc-bubble-head">
          <span className="disc-bubble-author">{reviewer.display_name}</span>
          <span className="disc-bubble-meta">
            评分 · 方案 <span className="mono disc-review-ref" title={proposalId || undefined}>{proposalId || "—"}</span>
          </span>
          <span className="disc-score-total">
            总分 <strong>{total}</strong>
          </span>
        </header>
        <dl className="disc-score-dims">
          {DIMENSIONS.map(([key, label]) => (
            <div className="disc-score-dim" key={key}>
              <dt>{label}</dt>
              <dd>{typeof scores[key] === "number" ? String(scores[key]) : "—"}</dd>
            </div>
          ))}
        </dl>
        <ul className="disc-review-gates">
          {HARD_GATES.map(([key, label]) => {
            const passed = gates[key] === true;
            return (
              <li key={key} className={`disc-gate ${passed ? "is-ok" : "is-over"}`}>
                <span className="disc-gate-mark" aria-hidden>
                  {passed ? "✓" : "✗"}
                </span>
                <span>{label}</span>
                <span className="disc-gate-state">{passed ? "通过" : "未通过"}</span>
              </li>
            );
          })}
        </ul>
        {summary && <p className="disc-review-summary">{summary}</p>}
      </div>
    </article>
  );
}

function LeaderBubble({ message, bot }: { message: DiscussionMessage; bot: AvatarBot }) {
  const action = readString(message.payload, "action");
  const label = LEADER_ACTIONS[action] || action || "发言";
  const text = readString(message.payload, "text");
  return (
    <article
      className="disc-bubble disc-bubble-leader"
      data-testid="disc-bubble-leader"
      data-action={action || undefined}
    >
      <BotAvatar bot={bot} size={32} className="disc-avatar" />
      <div className="disc-bubble-body">
        <header className="disc-bubble-head">
          <span className="disc-bubble-author">{bot.display_name}</span>
          <span className="disc-tag is-accent">Leader · {label}</span>
        </header>
        {text ? <p className="disc-bubble-text">{text}</p> : null}
      </div>
    </article>
  );
}

export function MessageBubble({ item, bots, session, loadProposalBody }: MessageBubbleProps) {
  if (item.type === "divider") {
    return <Divider text={item.text} />;
  }

  const { message } = item;
  if (message.kind === "user") {
    return (
      <article className="disc-bubble disc-bubble-user" data-testid="disc-bubble-user">
        <div className="disc-bubble-body">
          <header className="disc-bubble-head">
            <span className="disc-bubble-author">你</span>
            <span className="disc-tag is-accent">{message.payload.event === "supplement" ? "补充信息" : "项目想法"}</span>
          </header>
          <p className="disc-bubble-text">{readString(message.payload, "text")}</p>
        </div>
      </article>
    );
  }
  const bot = resolveBubbleBot(bots, message.bot_id);

  if (message.kind === "system") {
    return <SystemBubble message={message} />;
  }
  if (message.kind === "proposal") {
    return (
      <ProposalBubble
        message={message}
        bot={bot}
        session={session}
        loadProposalBody={loadProposalBody}
      />
    );
  }
  if (message.kind === "review") {
    return <ReviewBubble message={message} bots={bots} />;
  }
  return <LeaderBubble message={message} bot={bot} />;
}

export default MessageBubble;
