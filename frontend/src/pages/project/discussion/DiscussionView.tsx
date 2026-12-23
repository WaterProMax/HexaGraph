import { useCallback, useEffect, useId, useRef, useState } from "react";
import { CommentOutlined, SendOutlined } from "@ant-design/icons";
import { Link } from "react-router-dom";
import { ApiError, api } from "../../../api/client";
import type { BotInstance, DiscussionWorkflow } from "../../../api/types";
import type { TeamMember } from "../TeamStrip";
import { ApprovalBanner } from "./ApprovalBanner";
import { DesignSpecViewer } from "./DesignSpecViewer";
import { DiscussionDesign, type DesignStatus } from "./DiscussionDesign";
import { DiscussionChat } from "./DiscussionChat";
import { IdeaComposer, MAX_IDEA_LENGTH } from "./IdeaComposer";
import { DiscussionControls, ScorePanel, type DiscussionPendingAction } from "./ScorePanel";
import { RequirementScopePanel } from "./RequirementScopePanel";
import { RepositoryAnalysisAuthorization } from "./RepositoryAnalysisAuthorization";
import { SpecApprovalDialog } from "./SpecApprovalDialog";
import { SpecViewer } from "./SpecViewer";
import { StageBar } from "./StageBar";
import { deriveStage, deriveSynthesisStage, discussionControlFlags, type DiscussionStage } from "./deriveStage";
import { useDiscussionSession } from "./useDiscussionSession";

export type DiscussionViewProps = {
  projectId: string;
  /** Acting identity for every discussion request; may be empty before the team loads. */
  actorBotId: string;
  members: TeamMember[];
  bots: BotInstance[];
  onInvite: () => void;
  onPlanReady?: () => void;
};

/** Stages with a discussion control bar and score panel. */
const CHAT_STAGES: DiscussionStage[] = [
  "independent",
  "revise",
  "review",
  "leader",
  "approval",
  "terminated",
];

export const UNSEALED_BODY_TEXT = "正文尚未解封";

function actionErrorText(err: unknown): string {
  const message = (err as { message?: unknown } | null)?.message;
  return typeof message === "string" && message.trim() ? message : "操作失败，请稍后重试";
}

/**
 * Map a control failure to honest Chinese feedback. The discussion routes only
 * expose some categories directly (`budget_exhausted`); others arrive as
 * `invalid_status` with the real reason in the detail text, so we inspect the
 * message instead of pretending a category exists.
 */
function classifyControlError(err: unknown): { text: string; refresh: boolean } {
  if (err instanceof ApiError) {
    if (err.status === 403) {
      return { text: "没有权限执行该操作：只有本场讨论的 Leader 可以控制。", refresh: false };
    }
    if (err.status === 409) {
      const detail = `${err.message || ""} ${err.summary || ""}`.toLowerCase();
      if (err.category === "budget_exhausted" || detail.includes("budget_exhausted")) {
        return { text: "轮数或预算已用尽，本次操作未执行。", refresh: true };
      }
      if (detail.includes("manual_end_not_finalized")) {
        return { text: "本轮人工结束仍在安全停止中，请等待安全检查点完成后再试。", refresh: true };
      }
      if (err.category === "revision_conflict" || detail.includes("revision_conflict")) {
        return { text: "控制版本冲突，已刷新最新状态，请重试。", refresh: true };
      }
      return { text: "当前讨论状态不允许该操作，已刷新最新状态。", refresh: true };
    }
    if (err.status >= 500) {
      return { text: "控制请求未成功（服务器错误），请稍后重试。", refresh: false };
    }
  }
  return { text: actionErrorText(err), refresh: false };
}

type PlanStatus = "running" | "failed" | "ready";

const V21 = { planning_version: 2, planning_protocol: "2.1" } as const;

// A missing draft is safe to treat as default only if the browser can save a choice.
function usePlanningDraft(key: string, frozen: boolean, approved: boolean) {
  const [draft, setDraft] = useState<{
    key: string; v21: boolean; unavailable: boolean; confirmed: boolean; approved: boolean;
  }>();
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (!key || frozen || approved) return;
    const onStorage = (event: StorageEvent) => {
      if (event.key === key || event.key === null) setRevision((value) => value + 1);
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [key, frozen, approved]);

  useEffect(() => {
    if (!key) {
      setDraft(undefined);
      return;
    }
    if (frozen) {
      try { window.localStorage.removeItem(key); } catch { /* server already owns the choice */ }
      setDraft(undefined);
      return;
    }
    let v21 = false;
    let unavailable = false;
    try {
      const storage = window.localStorage;
      const saved = storage.getItem(key);
      v21 = saved === "2.1";
      if (saved === null) {
        const probe = `${key}:probe`;
        storage.setItem(probe, "2.1");
        unavailable = storage.getItem(probe) !== "2.1";
        storage.removeItem(probe);
      } else if (!v21) {
        unavailable = true;
      }
    } catch {
      unavailable = true;
    }
    setDraft((previous) => {
      // A failed draft write still needs confirmation even if storage recovered.
      if (approved && previous?.key === key && previous.unavailable) return { ...previous, approved };
      return { key, v21, unavailable, confirmed: false, approved };
    });
  }, [key, frozen, approved, revision]);

  function choose(v21: boolean, confirmed = false) {
    let unavailable = false;
    try {
      if (v21) window.localStorage.setItem(key, "2.1");
      else window.localStorage.removeItem(key);
      unavailable = window.localStorage.getItem(key) !== (v21 ? "2.1" : null);
    } catch {
      unavailable = true;
    }
    setDraft({ key, v21, unavailable, confirmed, approved });
  }

  // Hold automatic requests until the approval transition has re-read storage.
  return { draft: !frozen && draft?.key === key && draft.approved === approved ? draft : undefined, choose };
}

function DiscussionPlan({ sessionId, actorBotId, workflow, planning, onStatusChange }: {
  planning?: typeof V21;
  sessionId: string;
  actorBotId: string;
  workflow?: DiscussionWorkflow;
  onStatusChange: (status: PlanStatus, runId?: string) => void;
}) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ runId: string; error: string; state: "ready" | "failed" | "missing" | "read_error" } | null>(null);
  const statusRef = useRef(onStatusChange);
  statusRef.current = onStatusChange;
  const existingRunId = workflow?.run_id || "";

  useEffect(() => {
    let active = true;
    setResult(null);
    if (!actorBotId) return;
    statusRef.current("running");
    const load = async () => {
      try {
        if (existingRunId) {
          const run = await api.run(existingRunId);
          const gates: Array<{ kind: string; status: string; payload?: { retry?: string; errors?: string[] } }> = run.gates || [];
          const latestPlanGate = [...gates].reverse().find(
            (gate) => gate.kind === "PLAN基线确认" || (
              gate.kind === "文档检查失败" && gate.status === "pending" && gate.payload?.retry === "plan"
            ),
          );
          if (!active) return;
          if (latestPlanGate?.kind === "PLAN基线确认" || run.workflow?.plan_approved) {
            setResult({ runId: existingRunId, error: "", state: "ready" });
            statusRef.current("ready", existingRunId);
          } else if (latestPlanGate) {
            setResult({ runId: existingRunId, error: latestPlanGate.payload?.errors?.[0] || "任务计划校验失败", state: "failed" });
            statusRef.current("failed", existingRunId);
          } else {
            setResult({ runId: existingRunId, error: "", state: "missing" });
            statusRef.current("failed", existingRunId);
          }
          return;
        }
        // Older sessions without a linked design run retain their legacy entry.
        const plan = await api.planDiscussion(sessionId, actorBotId, planning);
        if (!plan?.run_id) throw new Error("后端未返回任务计划，请重试。");
        if (active) {
          setResult({ runId: plan.run_id, error: "", state: "ready" });
          statusRef.current("ready", plan.run_id);
        }
      } catch (err) {
        if (active) {
          setResult({ runId: existingRunId, error: actionErrorText(err), state: existingRunId ? "read_error" : "failed" });
          statusRef.current("failed");
        }
      }
    };
    void load();
    return () => { active = false; };
  }, [sessionId, actorBotId, existingRunId, attempt]);

  const startPlan = async () => {
    setResult(null);
    statusRef.current("running");
    try {
      await api.planDiscussion(sessionId, actorBotId, planning);
      setAttempt((previous) => previous + 1);
    } catch (err) {
      setResult({ runId: existingRunId, error: actionErrorText(err), state: "failed" });
      statusRef.current("failed", existingRunId);
    }
  };

  if (!actorBotId) return <p>请设置项目 Leader。</p>;
  if (!result) return (
    <div className="disc-plan-state" role="status">
      <span className="disc-plan-state-dot" aria-hidden="true" />
      <span>{existingRunId ? "正在读取任务计划状态…" : "Leader 正在拆解任务和编排依赖…"}</span>
    </div>
  );
  if (result.state === "read_error") return (
    <div className="disc-plan-result">
      <p role="alert" className="disc-view-error">{result.error}</p>
      <button type="button" className="disc-button-secondary" onClick={() => setAttempt((previous) => previous + 1)}>
        重新读取状态
      </button>
    </div>
  );
  if (result.state === "missing") return (
    <div className="disc-plan-result">
      <p role="status">任务计划尚未生成</p>
      <button type="button" className="disc-button-secondary" onClick={() => void startPlan()}>开始任务拆解</button>
    </div>
  );
  if (result.error) return (
    <div className="disc-plan-result">
      <p role="alert" className="disc-view-error">{result.error}</p>
      {result.runId ? (
        <Link className="disc-button-secondary" to={`/workstation/${result.runId}`}>查看错误并确认重试</Link>
      ) : (
        <button type="button" className="disc-button-secondary" onClick={() => setAttempt((previous) => previous + 1)}>
          重新生成任务计划
        </button>
      )}
    </div>
  );
  // v3：架构图链接已删除；设计规格改由摘要区的「查看设计规格」本页弹窗回看。
  return (
    <Link className="disc-btn disc-plan-link" to={`/workstation/${result.runId}`}>
      查看任务编排
    </Link>
  );
}

/**
 * Composes the whole discussion flow: progress bar, idea composer, chat + score panel,
 * approval dialog and the approved-spec summary. Only the pending protocol choice
 * is stored locally; a linked run or explicit server protocol takes precedence.
 */
export function DiscussionView({
  projectId,
  actorBotId,
  members,
  bots,
  onInvite,
  onPlanReady,
}: DiscussionViewProps) {
  const { loading, error, session, sessions, messages, timeline, reviews, connection, refresh } =
    useDiscussionSession(projectId, actorBotId);
  const stage = deriveStage(session);
  const synthesisStage = deriveSynthesisStage(session);
  const controlFlags = discussionControlFlags(session, actorBotId);
  const activeSessionId = session?.session_id ?? "";
  const protocol = (session as { planning_protocol?: string } | null)?.planning_protocol;
  const frozen = Boolean(protocol || session?.workflow?.run_id);
  const draftKey = controlFlags.canControl && session?.project_id === projectId
    ? `hexagraph.planning:${JSON.stringify([projectId, activeSessionId, actorBotId])}` : "";
  const { draft, choose } = usePlanningDraft(draftKey, frozen, session?.status === "approved");
  const planning = protocol === "2.1" || draft?.v21 ? V21 : undefined;
  const awaitingDraft = session?.project_id !== projectId || (Boolean(draftKey) && !frozen && !draft);
  const confirmProtocol = draft?.unavailable && !draft.confirmed ? (
    <div role="alert">
      <p>浏览器无法可靠保存或读取规划协议，请确认本次选择。</p>
      <button type="button" className="disc-btn" onClick={() => choose(true, true)}>
        使用 V2.1 {stage === "design" ? "生成设计" : "生成计划"}
      </button>
      <button type="button" className="disc-button-secondary" onClick={() => choose(false, true)}>
        使用默认协议
      </button>
    </div>
  ) : null;

  const [approvalOpen, setApprovalOpen] = useState(false);
  const [specOpen, setSpecOpen] = useState(false);
  const [designSpecOpen, setDesignSpecOpen] = useState(false);
  const [designSpecRunId, setDesignSpecRunId] = useState("");
  const [pendingAction, setPendingAction] = useState<DiscussionPendingAction | null>(null);
  const [actionError, setActionError] = useState("");
  const [supplement, setSupplement] = useState("");
  const [planState, setPlanState] = useState<{ sessionId: string; status: PlanStatus; runId?: string }>();
  const [designState, setDesignState] = useState<{ sessionId: string; status: DesignStatus }>();
  const [designHistoryOpen, setDesignHistoryOpen] = useState(false);
  const headingId = useId();
  const actionBusyRef = useRef(false);
  const actionBusy = pendingAction !== null;
  // Latest session id, compared after every await so a response for a previous
  // project/session can never write an error, refresh, or clear a new draft.
  const sessionIdRef = useRef(activeSessionId);
  sessionIdRef.current = activeSessionId;

  useEffect(() => {
    // Switching sessions abandons the old action UI; the old promise still
    // resolves, but its guarded handlers will no longer touch this session.
    actionBusyRef.current = false;
    setPendingAction(null);
    setActionError("");
    setDesignHistoryOpen(false);
  }, [activeSessionId]);

  // Auto-open the approval dialog once per approval stage; a user close must not reopen it.
  const autoOpenedRef = useRef<string | null>(null);
  useEffect(() => {
    if (stage !== "approval" || !session) {
      autoOpenedRef.current = null;
      return;
    }
    if (autoOpenedRef.current === session.session_id) return;
    autoOpenedRef.current = session.session_id;
    setApprovalOpen(true);
  }, [stage, session]);

  useEffect(() => {
    if (stage !== "approval") setApprovalOpen(false);
    if (stage !== "approved" && stage !== "design") {
      setSpecOpen(false);
      setDesignSpecOpen(false);
    }
  }, [stage]);

  // 设计规格回看：优先 workflow 投影里的 run_id，计划生成后也可用同一 run。
  const designRunId =
    session?.workflow?.run_id ||
    (planState?.sessionId === activeSessionId ? planState.runId ?? "" : "");
  const openDesignSpec = (runId?: string) => {
    setDesignSpecRunId(runId ?? designRunId);
    setSpecOpen(false);
    setDesignSpecOpen(true);
  };
  const openSpec = () => {
    setDesignSpecOpen(false);
    setSpecOpen(true);
  };

  const proposalCache = useRef(new Map<string, Promise<string>>());
  const sessionId = session?.session_id ?? "";
  const loadProposalBody = useCallback(
    (proposalId: string, sourceId = sessionId): Promise<string> => {
      if (!sourceId) return Promise.resolve(UNSEALED_BODY_TEXT);
      const key = `${actorBotId}:${sourceId}:${proposalId}`;
      const cached = proposalCache.current.get(key);
      if (cached) return cached;
      const pending = api
        .discussionProposals(sourceId, actorBotId)
        .then((result) => {
          const items = Array.isArray(result?.items) ? result.items : [];
          const found = items.find((item) => item?.proposal_id === proposalId);
          if (!found?.body_md) proposalCache.current.delete(key);
          return found?.body_md ?? UNSEALED_BODY_TEXT;
        })
        .catch((err) => {
          proposalCache.current.delete(key);
          throw err;
        });
      proposalCache.current.set(key, pending);
      return pending;
    },
    [sessionId, actorBotId],
  );

  const withSession = async (
    action: (sessionId: string) => Promise<unknown>,
    pending: DiscussionPendingAction,
  ) => {
    if (!session || actionBusyRef.current) return false;
    const requestSessionId = session.session_id;
    actionBusyRef.current = true;
    setPendingAction(pending);
    setActionError("");
    try {
      await action(requestSessionId);
      if (sessionIdRef.current !== requestSessionId) return false;
      refresh();
      return true;
    } catch (err) {
      if (sessionIdRef.current !== requestSessionId) return false;
      const { text, refresh: shouldRefresh } = classifyControlError(err);
      if (shouldRefresh) refresh();
      setActionError(text);
      return false;
    } finally {
      actionBusyRef.current = false;
      if (sessionIdRef.current === requestSessionId) setPendingAction(null);
    }
  };

  const reviseScope = (text: string) => {
    const version = session?.requirement_scope?.version;
    if (version === undefined) return Promise.resolve(false);
    return withSession(
      (id) => api.clarifyDiscussionScope(id, { expected_version: version, text }, actorBotId),
      "scope",
    );
  };
  const adoptScope = (version: number) =>
    withSession((id) => api.adoptDiscussionScope(id, version, actorBotId), "scope");

  const pause = () =>
    withSession((id) => {
      const revision = session?.control_revision;
      return revision === undefined
        ? api.pauseDiscussion(id, actorBotId)
        : api.pauseDiscussion(id, actorBotId, revision);
    }, "pause");
  const resume = (skipBotIds?: string[]) =>
    withSession((id) => {
      const revision = session?.control_revision;
      return api.resumeDiscussion(
        id,
        {
          skip_bot_ids: skipBotIds,
          ...(revision === undefined ? {} : { expected_revision: revision }),
        },
        actorBotId,
      );
    }, "resume");
  const terminate = () =>
    withSession((id) => api.terminateDiscussion(id, actorBotId), "terminate");
  const requireRevision = (): number => {
    const revision = session?.control_revision;
    if (revision === undefined) throw new Error("控制版本缺失，请刷新后重试");
    return revision;
  };
  const endRound = (reason: string) =>
    withSession(
      (id) =>
        api.endDiscussionRound(
          id,
          { expected_revision: requireRevision(), reason, confirm: true },
          actorBotId,
        ),
      "end-round",
    );
  const startRound = async () => {
    if (!session || actionBusyRef.current) return false;
    const requestSessionId = session.session_id;
    const revision = session.control_revision;
    if (revision === undefined) {
      setActionError("控制版本缺失，请刷新后重试。");
      return false;
    }
    actionBusyRef.current = true;
    setPendingAction("start-round");
    setActionError("");
    try {
      try {
        await api.startDiscussionRound(
          requestSessionId,
          { expected_revision: revision },
          actorBotId,
        );
      } catch (err) {
        if (sessionIdRef.current !== requestSessionId) return false;
        const { text, refresh: shouldRefresh } = classifyControlError(err);
        if (shouldRefresh) refresh();
        setActionError(text);
        return false;
      }
      if (sessionIdRef.current !== requestSessionId) return false;
      try {
        // rounds/start only prepares the round; the driver starts explicitly.
        await api.runDiscussion(requestSessionId, actorBotId);
      } catch {
        if (sessionIdRef.current !== requestSessionId) return false;
        // The round already exists: never re-issue rounds/start and create a
        // second one; refresh the true state and let the user retry /run.
        setActionError("新轮已创建，但未能成功启动；已刷新真实状态，请稍后重试启动。");
        refresh();
        return false;
      }
      if (sessionIdRef.current !== requestSessionId) return false;
      refresh();
      return true;
    } finally {
      actionBusyRef.current = false;
      if (sessionIdRef.current === requestSessionId) setPendingAction(null);
    }
  };

  useEffect(() => {
    if (!session?.pause_requested || session.paused) return;
    const timer = window.setInterval(() => refresh(), 1500);
    return () => window.clearInterval(timer);
  }, [refresh, session?.pause_requested, session?.paused]);

  const activeMembers = members.filter((member) => member.status === "active");
  const participantBotIds = activeMembers.map((member) => member.bot_id);
  const hasLeader = activeMembers.some((member) => member.is_leader);
  // The session status is authoritative even if a lifecycle SSE event has not
  // advanced the derived stage yet: once the discussion has started, the user
  // must be able to supplement it immediately.
  const tokenBudgetExhausted = Boolean(
    session &&
      typeof session.budget.max_tokens === "number" &&
      typeof session.tokens_used === "number" &&
      session.tokens_used >= session.budget.max_tokens,
  );
  const canSupplement = Boolean(
    session &&
      session.status !== "draft" &&
      session.status !== "rejected" &&
      session.status !== "approved" &&
      session.status !== "terminated" &&
      session.status !== "budget_exhausted",
  );
  const showIdeaComposer =
    stage === "idea" &&
    !loading &&
    !error &&
    (!session || session.status === "draft" || session.status === "rejected");
  const designStatus = designState?.sessionId === activeSessionId
    ? designState.status
    : stage === "design" ? "unknown" : undefined;
  const designStatusLabel = designStatus === "awaiting_confirmation"
    ? "设计待确认"
    : designStatus === "approving"
      ? "设计已确认"
    : designStatus === "failed"
      ? "设计生成失败"
      : designStatus === "blocked"
        ? "设计需要处理"
        : designStatus === "unknown"
          ? "读取设计状态"
          : "设计生成中";

  return (
    <section className="disc-view" data-testid="disc-view" data-stage={stage} aria-labelledby={headingId}>
      {loading && !session && (
        <p className="disc-view-status" role="status" data-testid="disc-loading">
          正在加载讨论…
        </p>
      )}
      {error && (
        <p className="disc-view-error" role="alert" data-testid="disc-error">
          讨论加载失败：{error}
        </p>
      )}
      {connection === "error" && (
        <p className="disc-connection-hint" role="status" data-testid="disc-connection-hint">
          实时连接不可用，正在尝试重连或轮询
        </p>
      )}
      {actionError && (
        <p className="disc-view-error" role="alert" data-testid="disc-action-error">
          {actionError}
        </p>
      )}

      {stage === "approval" && (
        <ApprovalBanner round={session?.current_round} onOpen={() => setApprovalOpen(true)} />
      )}

      <div className="disc-layout" data-testid="disc-layout">
        <section className="disc-conversation glass-panel" aria-labelledby={headingId}>
          <header className="disc-conversation-head">
            <h2 id={headingId}><CommentOutlined aria-hidden /> {stage === "design" && !designHistoryOpen ? "设计规格" : "项目讨论"}</h2>
            <span className={`disc-tag ${designStatus === "failed" || designStatus === "blocked" ? "is-over" : "is-muted"}`}>
              {stage === "design"
                ? designStatusLabel
                : stage === "terminated"
                ? controlFlags.budgetExhausted
                  ? "预算已用尽"
                  : "已结束"
                : controlFlags.manual
                  ? controlFlags.settledManual
                    ? "人工结束本轮"
                    : "正在结束本轮"
                  : session?.paused
                    ? "已暂停"
                    : stage === "approval"
                      ? "等待确认"
                      : stage === "approved"
                        ? "规格已确认"
                        : stage === "idea"
                          ? "待开始"
                          : stage === "scope"
                            ? "确认范围"
                          : "讨论中"}
            </span>
            {session && CHAT_STAGES.includes(stage) && (
              <DiscussionControls
                session={session}
                busy={actionBusy}
                canControl={controlFlags.canControl}
                pendingAction={pendingAction}
                onPause={pause}
                onResume={resume}
                onTerminate={terminate}
                onEndRound={endRound}
                onStartRound={startRound}
              />
            )}
          </header>
          {stage === "design" && !designHistoryOpen ? (
            awaitingDraft ? null : confirmProtocol ?? <DiscussionDesign
              key={sessionId}
              planning={planning}
              sessionId={sessionId}
              actorBotId={actorBotId}
              runIdHint={session?.workflow?.run_id || ""}
              onApproved={refresh}
              onViewFull={(runId) => openDesignSpec(runId)}
              onStateChange={(status) => setDesignState({ sessionId, status })}
            />
          ) : stage === "scope" && session?.requirement_scope ? (
            <RequirementScopePanel
              scope={session.requirement_scope}
              adoptedVersion={session.adopted_scope_version}
              report={session.requirement_report}
              busy={actionBusy}
              onRevise={reviseScope}
              onAdopt={adoptScope}
            />
          ) : (
            <DiscussionChat
              timeline={timeline}
              bots={bots}
              stage={stage}
              session={session}
              sessions={sessions}
              loadProposalBody={loadProposalBody}
              emptyText={stage === "idea" ? "你想让团队做什么？" : undefined}
            />
          )}
          {stage === "design" && (
            <div className="disc-design-history-bar">
            <button
              type="button"
              className="disc-design-history"
              aria-pressed={designHistoryOpen}
              onClick={() => setDesignHistoryOpen((open) => !open)}
            >
              <span className="disc-history-icon" aria-hidden>↶</span>
              <span>{designHistoryOpen ? "返回设计规格" : "查看讨论与评分记录"}</span>
              <span className="disc-history-arrow" aria-hidden>↗</span>
            </button>
            </div>
          )}
          {showIdeaComposer && (
            <IdeaComposer
              key={sessionId || projectId}
              projectId={projectId}
              actorBotId={actorBotId}
              participantBotIds={participantBotIds}
              memberCount={activeMembers.length}
              hasLeader={hasLeader}
              draft={session?.status === "draft" ? session : undefined}
              onInvite={onInvite}
              onStarted={refresh}
            />
          )}
          {canSupplement && stage !== "scope" && (
            <form className="disc-composer disc-supplement" onSubmit={async (event) => {
              event.preventDefault();
              const value = supplement.trim();
              if (!value) return;
              const saved = (session?.protocol_version ?? 1) >= 2
                ? await reviseScope(value)
                : await withSession((id) => api.supplementDiscussion(id, value, actorBotId), "supplement");
              if (saved) setSupplement("");
            }}>
              <label className="disc-composer-field">
                <span className="disc-composer-label">补充信息</span>
                <textarea
                  className="disc-composer-input"
                  rows={2}
                  maxLength={MAX_IDEA_LENGTH}
                  value={supplement}
                  onChange={(event) => setSupplement(event.target.value)}
                  placeholder="补充范围、约束或验收条件"
                  disabled={actionBusy || tokenBudgetExhausted}
                />
              </label>
              <div className="disc-composer-actions">
                <span className="disc-composer-hint">
                  {tokenBudgetExhausted
                    ? "本会话 token 预算已耗尽，请打回创建新会话。"
                    : (session?.protocol_version ?? 1) >= 2
                      ? "补充会生成新的范围版本；你采用后才会替换当前讨论前提。"
                      : "补充会先交给协调模型，再通知尚未完成的 Bot。已经展示的方案不会被删掉。"}
                </span>
                <button type="submit" className="disc-btn disc-plan-link" disabled={actionBusy || tokenBudgetExhausted || !supplement.trim()}>
                  <SendOutlined aria-hidden /> 发送补充
                </button>
              </div>
            </form>
          )}
        </section>
        <aside className="disc-side" aria-label="讨论进度和产物">
          <StageBar
            stage={stage}
            round={session?.current_round}
            synthesisStage={synthesisStage}
            planReady={planState?.sessionId === sessionId && planState.status === "ready"}
            planFailed={planState?.sessionId === sessionId && planState.status === "failed"}
            designStatus={designStatus}
          />
          {session && draft && session.status !== "approved" && stage !== "terminated" && (
            <section className="disc-spec-summary glass-panel disc-protocol">
              <label id={`${headingId}-protocol-label`} htmlFor={`${headingId}-protocol`}>规划协议</label>
              <select
                id={`${headingId}-protocol`}
                aria-label="规划协议"
                aria-describedby={`${headingId}-protocol-hint`}
                value={planning ? "2.1" : ""}
                onChange={(event) => choose(event.target.value === "2.1")}
              >
                <option value="">默认（沿用会话版本）</option>
                <option value="2.1">V2.1</option>
              </select>
              <small id={`${headingId}-protocol-hint`}>请在批准需求规格前选择，进入设计后不可切换。</small>
              {draft.unavailable && <small role="alert">无法保存规划协议，进入设计时请再次确认。</small>}
            </section>
          )}
          {session && CHAT_STAGES.includes(stage) && (
            <>
              {stage === "terminated" && (
                <p className="disc-readonly-note" role="status" data-testid="disc-readonly-note">
                  {controlFlags.budgetExhausted
                    ? "轮数或预算已用尽，讨论已停止；消息和评分仍可查看，可查看历史或使用补充入口。"
                    : "讨论已终止，消息和评分仍可查看。"}
                </p>
              )}
              <ScorePanel
                session={session}
                reviews={reviews}
                messages={messages}
                bots={bots}
                busy={actionBusy || stage === "terminated"}
                showControls={false}
                onPause={pause}
                onResume={resume}
                onTerminate={terminate}
              />
            </>
          )}
          {stage === "design" && (
            <section className="disc-spec-summary disc-design-summary glass-panel" data-testid="disc-design-summary">
              <RepositoryAnalysisAuthorization
                sessionId={sessionId}
                actorBotId={actorBotId}
                authorization={session?.repository_analysis_authorization}
                onSaved={refresh}
              />
              <p className={`disc-design-side-status is-${designStatus || "running"}`} role="status">
                {designStatusLabel}
              </p>
              <div className="disc-design-doc-actions">
                {session?.workflow?.run_id && (
                  <button type="button" className="disc-btn" onClick={() => openDesignSpec()}>
                    查看设计快照
                  </button>
                )}
                <button type="button" className="disc-button-secondary disc-design-spec-link" onClick={openSpec}>
                  查看需求规格
                </button>
              </div>
            </section>
          )}
          {stage === "approved" && (
            <section className="disc-spec-summary glass-panel" data-testid="disc-spec-summary">
              <RepositoryAnalysisAuthorization
                sessionId={sessionId}
                actorBotId={actorBotId}
                authorization={session?.repository_analysis_authorization}
                onSaved={refresh}
              />
              <div className="disc-spec-links-label">项目文档</div>
              <div className="disc-spec-summary-actions">
                <button type="button" className="disc-btn" onClick={openSpec}>
                  查看需求规格
                </button>
                <button type="button" className="disc-btn" onClick={() => openDesignSpec()}>
                  查看设计规格
                </button>
                {awaitingDraft ? null : confirmProtocol ?? <DiscussionPlan
                  key={sessionId}
                  planning={planning}
                  sessionId={sessionId}
                  actorBotId={actorBotId}
                  workflow={session?.workflow}
                  onStatusChange={(status, runId) => {
                    setPlanState({ sessionId, status, runId });
                    if (status === "ready") onPlanReady?.();
                  }}
                />}
              </div>
            </section>
          )}
        </aside>
      </div>

      {(stage === "approved" || stage === "design") && (
        <>
          <SpecViewer open={specOpen} onClose={() => setSpecOpen(false)} sessions={sessions} />
          <DesignSpecViewer
            open={designSpecOpen}
            runId={designSpecRunId}
            status={designStatus}
            onClose={() => setDesignSpecOpen(false)}
          />
        </>
      )}

      {stage === "approval" && session && (
        <SpecApprovalDialog
          open={approvalOpen}
          projectId={projectId}
          actorBotId={actorBotId}
          session={session}
          sessions={sessions}
          messages={messages}
          bots={bots}
          reviews={reviews}
          onClose={() => setApprovalOpen(false)}
          onApproved={() => {
            setApprovalOpen(false);
            refresh();
          }}
          onRestarted={() => {
            setApprovalOpen(false);
            refresh();
          }}
          onSupplemented={() => {
            setApprovalOpen(false);
            refresh();
          }}
        />
      )}
    </section>
  );
}

export default DiscussionView;
