import { useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { DissentResolutionDialog } from "./DissentResolutionDialog";
import { collectDissentQuestions, extractOpenQuestions } from "./dissentResolution";
import { matchesRejectedSpec, rejectedVersions } from "./specRevision";
import { ApiError, api } from "../../../api/client";
import type {
  BotInstance,
  DiscussionMessage,
  DiscussionSession,
  ReviewBallot,
} from "../../../api/types";

export type SpecApprovalDialogProps = {
  open: boolean;
  projectId: string;
  actorBotId: string;
  session: DiscussionSession;
  sessions?: DiscussionSession[];
  messages: DiscussionMessage[];
  bots: BotInstance[];
  reviews: ReviewBallot[];
  onClose: () => void;
  onApproved: (updated: DiscussionSession) => void;
  onRestarted: (created: DiscussionSession) => void;
  onSupplemented?: () => void;
};

type ScoreRow = {
  proposalId: string;
  average: number;
  votes: number;
};

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return "操作失败，请稍后重试";
}

function questionKey(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

function ballotTotal(ballot: ReviewBallot): number {
  return Object.values(ballot.scores ?? {}).reduce(
    (sum, score) => sum + (Number.isFinite(score) ? Number(score) : 0),
    0,
  );
}

function summaryRows(reviews: ReviewBallot[]): ScoreRow[] {
  const grouped = new Map<string, { sum: number; votes: number }>();
  for (const ballot of reviews) {
    const entry = grouped.get(ballot.proposal_id) ?? { sum: 0, votes: 0 };
    entry.sum += ballotTotal(ballot);
    entry.votes += 1;
    grouped.set(ballot.proposal_id, entry);
  }
  return [...grouped.entries()]
    .map(([proposalId, entry]) => ({
      proposalId,
      average: entry.votes ? entry.sum / entry.votes : 0,
      votes: entry.votes,
    }))
    .sort((a, b) => a.proposalId.localeCompare(b.proposalId));
}

function proposalAuthorLabels(
  messages: DiscussionMessage[],
  bots: BotInstance[],
): Map<string, string> {
  const botNames = new Map(bots.map((bot) => [bot.bot_id, bot.display_name]));
  const labels = new Map<string, string>();
  for (const message of messages) {
    if (message.kind !== "proposal") continue;
    const proposalId =
      typeof message.payload?.proposal_id === "string" ? message.payload.proposal_id : "";
    if (!proposalId || labels.has(proposalId)) continue;
    const authorId = message.bot_id;
    labels.set(proposalId, authorId ? botNames.get(authorId) ?? authorId : "未知作者");
  }
  return labels;
}

function passedGateCount(reviews: ReviewBallot[]): number {
  const gates = new Set<string>();
  for (const ballot of reviews) {
    for (const gate of Object.keys(ballot.hard_gate_results ?? {})) gates.add(gate);
  }
  return [...gates].filter((gate) =>
    reviews.every((ballot) => ballot.hard_gate_results?.[gate] === true),
  ).length;
}

function spreadLabel(rows: ScoreRow[], threshold: number | null): string {
  if (rows.length === 0) return "分差 —";
  const averages = rows.map((row) => row.average);
  const spread = Math.max(...averages) - Math.min(...averages);
  const base = `分差 ${spread.toFixed(1)}`;
  return threshold === null ? base : `${base} / 阈值 ${threshold.toFixed(1)}`;
}

export function SpecApprovalDialog({
  open,
  projectId,
  actorBotId,
  session,
  sessions = [],
  messages,
  bots,
  reviews,
  onClose,
  onApproved,
  onRestarted,
  onSupplemented,
}: SpecApprovalDialogProps) {
  const [approving, setApproving] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [showReject, setShowReject] = useState(false);
  const [changeMode, setChangeMode] = useState<"resynthesize" | "revise_round" | null>(null);
  const [rejectComment, setRejectComment] = useState("");
  const [resolutionOpen, setResolutionOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const rejectRef = useRef<HTMLTextAreaElement | null>(null);
  const busy = approving || rejecting;

  useEffect(() => {
    if (!open) return;
    setApproving(false);
    setRejecting(false);
    setShowReject(false);
    setChangeMode(null);
    setRejectComment("");
    setResolutionOpen(false);
    setError(null);
  }, [open, session.session_id]);

  useEffect(() => {
    if (!open || resolutionOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, onClose, resolutionOpen]);

  useEffect(() => {
    if (showReject) rejectRef.current?.focus();
  }, [showReject]);

  const packageData = session.decision_package;
  const leaderName = useMemo(
    () => bots.find((bot) => bot.bot_id === session.leader_bot_id)?.display_name ?? "",
    [bots, session.leader_bot_id],
  );
  const questions = useMemo(
    () =>
      packageData
        ? collectDissentQuestions(packageData.dissent_items ?? [], packageData.body_md, leaderName)
        : [],
    [packageData, leaderName],
  );
  const bodyQuestionKeys = useMemo(
    () => new Set(extractOpenQuestions(packageData?.body_md ?? "").map(questionKey)),
    [packageData],
  );
  const unlistedQuestions = useMemo(
    () => questions.filter((question) => !bodyQuestionKeys.has(questionKey(question.text))),
    [questions, bodyQuestionKeys],
  );
  if (!open || !packageData) return null;

  const rows = summaryRows(reviews);
  const authorLabels = proposalAuthorLabels(messages, bots);
  const passedGates = passedGateCount(reviews);
  const dissentCount = questions.length;
  const threshold =
    typeof session.budget.score_gap_threshold === "number"
      ? session.budget.score_gap_threshold
      : null;
  const lintReport = (session.checkpoint?.lint_report ?? undefined) as
    | { ok?: boolean; issues?: Array<{ severity?: string }> }
    | undefined;
  const synthesisStage = String(session.checkpoint?.synthesis_stage ?? "");
  const lintErrors = Array.isArray(lintReport?.issues)
    ? lintReport!.issues!.filter((issue) => issue.severity === "error").length
    : 0;
  const lintState =
    lintReport?.ok === false || synthesisStage === "lint_blocked"
      ? "blocked"
      : lintReport?.ok === true
        ? "passed"
        : "unknown";
  const postReview = session.post_review_summary ?? [];
  const postBlocked = postReview.some(
    (verdict) => (verdict.blocking_issues ?? []).length > 0,
  );
  const postReviewState =
    postReview.length === 0 ? "unknown" : postBlocked ? "blocked" : "passed";
  const postReviewNotes = postReview.reduce(
    (count, verdict) => count + (verdict.non_blocking_notes ?? []).length,
    0,
  );
  const rejectCommentValid = rejectComment.trim().length > 0;
  const rejected = rejectedVersions(session, sessions);
  const unchanged = matchesRejectedSpec(session, rejected);
  const priorFeedback = rejected[0]?.resolution_comment;

  async function approve() {
    if (busy || unchanged) return;
    setError(null);
    setApproving(true);
    try {
      const updated = await api.resolveDiscussion(
        session.session_id,
        { decision: "approved" },
        actorBotId,
      );
      onApproved(updated);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setApproving(false);
    }
  }

  async function performReject(comment: string) {
    await api.resolveDiscussion(
      session.session_id,
      { decision: "rejected", comment },
      actorBotId,
    );
    const created = await api.createDiscussionSession(
      projectId,
      {
        leader_bot_id: session.leader_bot_id,
        participant_bot_ids: session.participant_bot_ids,
        requirement_snapshot: session.requirement_text,
        previous_session_id: session.session_id,
      },
      actorBotId,
    );
    await api.runDiscussion(created.session_id, actorBotId);
    onRestarted(created);
  }

  async function requestChanges(comment: string, mode: "resynthesize" | "revise_round") {
    await api.resolveDiscussion(
      session.session_id,
      { decision: "request_changes", comment, reopen_mode: mode },
      actorBotId,
    );
    onSupplemented?.();
  }

  async function rejectAndRestart() {
    const comment = rejectComment.trim();
    if (!comment || busy) return;
    setError(null);
    setRejecting(true);
    try {
      if (changeMode) {
        await requestChanges(comment, changeMode);
      } else {
        await performReject(comment);
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setRejecting(false);
    }
  }

  async function performSupplement(comment: string) {
    await api.supplementDiscussion(session.session_id, comment, actorBotId, {
      resolveDissent: true,
    });
    onSupplemented?.();
  }

  return (
    <div
      className="disc-dialog-mask"
      data-testid="disc-approval-mask"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="disc-dialog disc-approval-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="disc-approval-title"
        data-testid="disc-approval-dialog"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="disc-dialog-head">
          <h2 id="disc-approval-title">需求规格待你审批</h2>
          <button type="button" className="disc-dialog-close" aria-label="关闭" onClick={onClose}>
            ×
          </button>
        </header>

        <div className="disc-dialog-summary" aria-label="审批摘要">
          <span className="disc-summary-chip">第 {session.current_round} 轮</span>
          <span className="disc-summary-chip">{spreadLabel(rows, threshold)}</span>
          <span className="disc-summary-chip">硬门槛 {passedGates}/3</span>
          <span className="disc-summary-chip">未解决分歧 {dissentCount} 条</span>
        </div>

        <div className="disc-quality-gate" data-testid="disc-quality-gate" aria-label="终稿质量门摘要">
          <span
            className={`disc-tag ${lintState === "blocked" ? "is-over" : lintState === "passed" ? "is-ok" : "is-muted"}`}
            data-testid="disc-quality-linter"
          >
            Linter{" "}
            {lintState === "blocked"
              ? `拦截（${lintErrors} 项错误）`
              : lintState === "passed"
                ? "通过"
                : "未运行"}
          </span>
          <span
            className={`disc-tag ${postReviewState === "blocked" ? "is-over" : postReviewState === "passed" ? "is-ok" : "is-muted"}`}
            data-testid="disc-quality-post-review"
          >
            终稿独立评审{" "}
            {postReviewState === "blocked"
              ? "阻塞"
              : postReviewState === "passed"
                ? "通过"
                : "未运行"}
          </span>
          {postReviewNotes > 0 && (
            <span className="disc-tag is-warn" data-testid="disc-quality-notes">
              非阻塞提示 {postReviewNotes} 条
            </span>
          )}
          {postReview.length > 0 && (
            <ul className="disc-quality-verdicts">
              {postReview.map((verdict, index) => (
                <li key={`${verdict.reviewer_bot_id}-${index}`}>
                  <strong>{bots.find((bot) => bot.bot_id === verdict.reviewer_bot_id)?.display_name ?? verdict.reviewer_bot_id}</strong>
                  ：{verdict.approved ? "pass" : "blocked"}
                  {verdict.summary ? ` · ${verdict.summary}` : ""}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="disc-dialog-body">
          {priorFeedback && <p className="disc-revision-note"><strong>上次驳回意见</strong> {priorFeedback}</p>}
          {unchanged && <p className="disc-view-error" role="alert">本版正文与被打回版本相同，请先修改需求规格。</p>}
          <ReactMarkdown>{packageData.body_md}</ReactMarkdown>
        </div>

        {(session.decision_revisions?.length ?? 0) > 0 && (
          <details className="disc-dialog-fold disc-revision-history" data-testid="disc-revision-history">
            <summary>历史版本（{session.decision_revisions!.length}）</summary>
            <ul className="disc-revision-list">
              {[...session.decision_revisions!].reverse().map((revision) => (
                <li key={revision.revision} data-testid={`disc-revision-${revision.revision}`}>
                  <div className="disc-revision-head">
                    <strong>rev {revision.revision}</strong>
                    <span className="disc-tag is-muted">{revision.status}</span>
                    <span className="mono muted" title={revision.package.sha256}>
                      {revision.package.sha256.slice(0, 12)}
                    </span>
                  </div>
                  {revision.comment && <p className="disc-revision-comment">{revision.comment}</p>}
                  <details>
                    <summary>查看正文</summary>
                    <div className="disc-dialog-body disc-revision-body">
                      <ReactMarkdown>{revision.package.body_md}</ReactMarkdown>
                    </div>
                  </details>
                </li>
              ))}
            </ul>
          </details>
        )}

        <details className="disc-dialog-fold" open={dissentCount > 0}>
          <summary>未解决分歧（{dissentCount}）</summary>
          {dissentCount === 0 ? (
            <p className="disc-dialog-empty">无</p>
          ) : unlistedQuestions.length === 0 ? (
            <div className="disc-dissent-resolve-row">
              <span className="disc-dialog-empty">
                正文「还没定的问题」已列出这 {dissentCount} 条，逐条确认后提交意见。
              </span>
            </div>
          ) : (
            <>
              <ul className="disc-dissent-list">
                {unlistedQuestions.map((question, index) => (
                  <li key={`${index}-${question.text}`}>{question.text}</li>
                ))}
              </ul>
              <div className="disc-dissent-resolve-row">
                <span className="disc-dialog-empty">
                  正文已列出的问题不重复展示；这里补列其余 {unlistedQuestions.length} 条。
                </span>
              </div>
            </>
          )}
        </details>

        <details className="disc-dialog-fold">
          <summary>评分汇总</summary>
          {rows.length === 0 ? (
            <p className="disc-dialog-empty">还没有评分。</p>
          ) : (
            <table className="disc-score-table">
              <thead>
                <tr>
                  <th scope="col">作者</th>
                  <th scope="col">平均总分</th>
                  <th scope="col">票数</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.proposalId}>
                    <td className="disc-score-author" title={row.proposalId}>
                      {authorLabels.get(row.proposalId) ?? "未知作者"}
                    </td>
                    <td>{row.average.toFixed(1)}</td>
                    <td>{row.votes}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </details>

        {showReject && (
          <section className="disc-reject">
            <label className="disc-reject-label" htmlFor="disc-reject-comment">
              {changeMode
                ? "修改意见（必填）"
                : "打回意见（必填）"}
            </label>
            <textarea
              id="disc-reject-comment"
              ref={rejectRef}
              className="disc-reject-input"
              aria-label="打回意见"
              value={rejectComment}
              rows={3}
              disabled={busy}
              onChange={(event) => setRejectComment(event.target.value)}
            />
            <div className="disc-reject-actions">
              <button
                type="button"
                className="disc-button-secondary"
                disabled={busy}
                onClick={() => {
                  setShowReject(false);
                  setChangeMode(null);
                  setRejectComment("");
                }}
              >
                取消
              </button>
              <button
                type="button"
                className="disc-button-secondary disc-button-danger"
                disabled={!rejectCommentValid || busy}
                onClick={rejectAndRestart}
              >
                {rejecting
                  ? "处理中…"
                  : changeMode === "resynthesize"
                    ? "确认并同会话重综合"
                    : changeMode === "revise_round"
                      ? "确认并开启修改轮"
                      : "确认打回并重新讨论"}
              </button>
            </div>
          </section>
        )}

        {error && (
          <p className="disc-dialog-error" role="alert">
            {error}
          </p>
        )}

        <footer className="disc-dialog-actions">
          {dissentCount > 0 && (
            <button
              type="button"
              className="disc-button-secondary"
              disabled={busy}
              onClick={() => setResolutionOpen(true)}
            >
              逐条确认分歧
            </button>
          )}
          <button
            type="button"
            className="disc-button-secondary"
            disabled={busy}
            onClick={() => {
              setChangeMode("resynthesize");
              setShowReject(true);
            }}
          >
            要求修改终稿
          </button>
          <button
            type="button"
            className="disc-button-secondary"
            disabled={busy}
            onClick={() => {
              setChangeMode("revise_round");
              setShowReject(true);
            }}
          >
            要求大改（开启修改轮）
          </button>
          <button
            type="button"
            className="disc-button-secondary"
            disabled={busy}
            onClick={() => {
              setChangeMode(null);
              setShowReject((visible) => !visible);
            }}
          >
            打回重新讨论
          </button>
          <button
            type="button"
            className="disc-button-primary"
            disabled={busy || unchanged}
            onClick={approve}
          >
            {approving ? "提交中…" : "通过，进入设计规格"}
          </button>
        </footer>
      </div>

      <DissentResolutionDialog
        open={resolutionOpen}
        questions={questions}
        onClose={() => setResolutionOpen(false)}
        onSupplement={async (comment) => {
          await performSupplement(comment);
          setResolutionOpen(false);
        }}
      />
    </div>
  );
}

export default SpecApprovalDialog;
