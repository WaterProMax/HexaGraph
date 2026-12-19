import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../../api/client";
import type {
  DesignDiagnostic,
  DesignReviewProgress,
  DiscussionDesignProgress,
  DiscussionWorkflow,
} from "../../../api/types";

export type DesignStatus = DiscussionDesignProgress["status"] | "unknown" | "approving";

type Gate = {
  id: string;
  kind: string;
  status: string;
  payload?: Record<string, any>;
};

type DesignRunSnapshot = {
  status?: string;
  gates?: Gate[];
  workflow?: DiscussionWorkflow;
};

export type DiscussionDesignProps = {
  planning?: { planning_version: 2; planning_protocol: "2.1" };
  sessionId: string;
  actorBotId: string;
  runIdHint: string;
  onApproved: () => void;
  onViewFull: (runId: string) => void;
  onStateChange: (status: DesignStatus) => void;
};

const STEPS = [
  ["spec", "Leader 整理 SPEC"],
  ["architect", "架构师生成设计"],
  ["check", "程序检查"],
  ["review_arch", "架构评审"],
  ["review_quality", "质量评审"],
] as const;

type StepKey = (typeof STEPS)[number][0];
type StepState = "done" | "current" | "failed" | "blocked" | "pending";

function actionErrorText(err: unknown): string {
  const message = (err as { message?: unknown } | null)?.message;
  return typeof message === "string" && message.trim() ? message : "操作失败，请稍后重试";
}

function reviewLabel(review: DesignReviewProgress, index: number): string {
  if (review.role === "review_arch") return "架构评审";
  if (review.role === "review_quality") return "质量评审";
  return review.reviewer || (index === 0 ? "架构评审" : "质量评审");
}

function stepStates(progress: DiscussionDesignProgress | null, status: DesignStatus): Record<StepKey, StepState> {
  const currentStep = (progress?.step || "spec") as StepKey;
  const currentIndex = Math.max(0, STEPS.findIndex(([key]) => key === currentStep));
  const finishedReviews = new Set((progress?.reviews ?? []).map((item) => item.role));
  const ready = status === "awaiting_confirmation";
  return Object.fromEntries(STEPS.map(([key], index) => {
    const reviewDone =
      (key === "review_arch" && finishedReviews.has("review_arch")) ||
      (key === "review_quality" && finishedReviews.has("review_quality"));
    if (ready || reviewDone || index < currentIndex) return [key, "done"];
    if (key === currentStep && status === "failed") return [key, "failed"];
    if (key === currentStep && status === "blocked") return [key, "blocked"];
    if (key === currentStep && status === "running") return [key, "current"];
    return [key, "pending"];
  })) as Record<StepKey, StepState>;
}

function snapshotAttempt(snapshot: DesignRunSnapshot): number {
  return Number(snapshot.workflow?.design_progress?.attempt || 0);
}

/** Stage-5 controller: POST /design is always called, including when workflow already has a run id. */
export function DiscussionDesign({
  planning,
  sessionId,
  actorBotId,
  runIdHint,
  onApproved,
  onViewFull,
  onStateChange,
}: DiscussionDesignProps) {
  const [runId, setRunId] = useState(runIdHint);
  const [run, setRun] = useState<DesignRunSnapshot | null>(null);
  const [requestError, setRequestError] = useState("");
  const [pollError, setPollError] = useState("");
  const [busy, setBusy] = useState<"" | "approve" | "reject" | "retry">("");
  const [rejectReason, setRejectReason] = useState("");
  const [reloadKey, setReloadKey] = useState(0);
  const [readVersion, setReadVersion] = useState(0);
  const epochRef = useRef(0);
  const latestAttemptRef = useRef(0);
  const stateRef = useRef(onStateChange);
  const approvedRef = useRef(onApproved);
  const notifiedApprovalRef = useRef(false);
  stateRef.current = onStateChange;
  approvedRef.current = onApproved;

  const acceptSnapshot = (snapshot: DesignRunSnapshot, epoch: number): boolean => {
    if (epoch !== epochRef.current) return false;
    const incomingAttempt = snapshotAttempt(snapshot);
    if (incomingAttempt > 0 && incomingAttempt < latestAttemptRef.current) return false;
    latestAttemptRef.current = Math.max(latestAttemptRef.current, incomingAttempt);
    setRun(snapshot);
    return true;
  };

  useEffect(() => {
    let active = true;
    const epoch = ++epochRef.current;
    latestAttemptRef.current = 0;
    notifiedApprovalRef.current = false;
    setRun(null);
    setRunId(runIdHint);
    setRequestError("");
    setPollError("");
    setRejectReason("");
    if (!actorBotId) return;
    const load = async () => {
      try {
        // The server, not runIdHint, decides whether an existing run is active,
        // complete, failed, or retryable. A plain reload never interrupts it.
        const result = planning
          ? await api.designDiscussion(sessionId, actorBotId, planning)
          : await api.designDiscussion(sessionId, actorBotId);
        if (!result?.run_id) throw new Error("后端未返回设计运行，请重试。");
        if (!active || epoch !== epochRef.current) return;
        latestAttemptRef.current = Math.max(latestAttemptRef.current, result.attempt || 0);
        setRunId(result.run_id);
        const snapshot = await api.run(result.run_id);
        if (active) acceptSnapshot(snapshot, epoch);
      } catch (err) {
        if (active && epoch === epochRef.current) setRequestError(actionErrorText(err));
      }
    };
    void load();
    return () => { active = false; };
    // runIdHint is only the initial display id; changes must not create paid model calls.
  }, [sessionId, actorBotId, reloadKey]);

  const gates = Array.isArray(run?.gates) ? run.gates : [];
  const pendingGate = [...gates].reverse().find((gate) => gate.status === "pending" && gate.kind === "DESIGN基线确认");
  const failedGate = [...gates].reverse().find((gate) => gate.status === "pending" && gate.kind === "文档检查失败");
  const otherGate = [...gates].reverse().find((gate) => gate.status === "pending" && gate !== pendingGate && gate !== failedGate);
  const progress = run?.workflow?.design_progress ?? null;
  const designApproved = run?.workflow?.design_approved === true;
  const status: DesignStatus = progress?.status ?? (
    pendingGate ? "awaiting_confirmation" :
      failedGate || run?.status === "stopped" || run?.status === "terminated" ? "failed" :
        otherGate ? "blocked" : run ? "running" : "unknown"
  );
  const displayStatus: DesignStatus = busy === "approve" || designApproved ? "approving" : status;
  const states = stepStates(progress, status);

  useEffect(() => {
    stateRef.current(displayStatus);
  }, [sessionId, displayStatus]);

  useEffect(() => {
    if (!designApproved || busy === "approve" || notifiedApprovalRef.current) return;
    notifiedApprovalRef.current = true;
    approvedRef.current();
  }, [designApproved, busy]);

  useEffect(() => {
    if (
      !runId || designApproved || busy === "approve" ||
      !["running", "blocked", "awaiting_confirmation"].includes(status)
    ) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const epoch = epochRef.current;
    const poll = async () => {
      try {
        const snapshot = await api.run(runId);
        if (active && acceptSnapshot(snapshot, epoch)) {
          setPollError("");
          setRequestError("");
        }
      } catch (err) {
        if (active && epoch === epochRef.current) setPollError(actionErrorText(err));
      } finally {
        if (active && epoch === epochRef.current) timer = setTimeout(poll, 1500);
      }
    };
    timer = setTimeout(poll, 1500);
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [runId, status, progress?.attempt, readVersion, designApproved, busy]);

  const retry = async () => {
    if (busy) return;
    setBusy("retry");
    setRequestError("");
    setPollError("");
    try {
      const result = await api.designDiscussion(sessionId, actorBotId, { retry: true, ...planning });
      if (!result?.run_id) throw new Error("后端未返回设计运行，请重试。");
      // Invalidate old load/poll responses only after the server accepted the new
      // attempt. A failed POST leaves any existing healthy polling untouched.
      const epoch = ++epochRef.current;
      latestAttemptRef.current = Math.max(latestAttemptRef.current, result.attempt || 0);
      setRunId(result.run_id);
      setReadVersion((value) => value + 1);
      const snapshot = await api.run(result.run_id);
      acceptSnapshot(snapshot, epoch);
    } catch (err) {
      setRequestError(actionErrorText(err));
    } finally {
      setBusy("");
    }
  };

  const approve = async () => {
    if (!pendingGate || busy) return;
    setBusy("approve");
    setRequestError("");
    try {
      await api.resolveGate(pendingGate.id, "approve", {});
      onApproved();
    } catch (err) {
      setRequestError(actionErrorText(err));
      setBusy("");
    }
  };

  const reject = async () => {
    if (!pendingGate || busy || !rejectReason.trim()) return;
    setBusy("reject");
    setRequestError("");
    try {
      const result = await api.resolveGate(pendingGate.id, "reject", { reason: rejectReason.trim() });
      latestAttemptRef.current = Math.max(latestAttemptRef.current, Number(result?.attempt || 0));
      const snapshot = await api.run(runId);
      acceptSnapshot(snapshot, epochRef.current);
      setRejectReason("");
    } catch (err) {
      setRequestError(actionErrorText(err));
      try {
        const snapshot = await api.run(runId);
        acceptSnapshot(snapshot, epochRef.current);
      } catch { /* keep the actionable request error */ }
    } finally {
      setBusy("");
    }
  };

  if (!actorBotId) return <p>请设置项目 Leader。</p>;
  if (busy === "approve" || designApproved) {
    return (
      <div className="disc-design-workspace disc-design-workspace--approving" data-testid="disc-design-workspace" data-status="approving">
        <div className="disc-design-approval-progress" role="status" data-testid="disc-design-wait">
          <span className="disc-design-approval-mark" aria-hidden="true">✓</span>
          <div>
            <strong>设计已确认</strong>
            <p>Leader 正在拆解任务和编排依赖…</p>
          </div>
        </div>
      </div>
    );
  }

  const failureMessage = progress?.message || failedGate?.payload?.errors?.join("；") || "设计规格生成失败";
  const gateErrors: unknown = failedGate?.payload?.errors;
  const failureErrors: string[] = progress?.errors?.length
    ? progress.errors
    : Array.isArray(gateErrors) ? gateErrors.filter((item): item is string => typeof item === "string") : [];
  const gateDiagnostics: unknown = failedGate?.payload?.diagnostics;
  const diagnostics: DesignDiagnostic[] = progress?.diagnostics?.length
    ? progress.diagnostics
    : Array.isArray(gateDiagnostics)
      ? gateDiagnostics.filter((item): item is DesignDiagnostic => Boolean(item) && typeof item === "object")
      : [];
  const design = pendingGate?.payload?.design ?? {};
  const modules: any[] = Array.isArray(design.modules) ? design.modules : [];
  const interfaces: any[] = Array.isArray(design.interfaces) ? design.interfaces : [];
  const gateReviews = Array.isArray(pendingGate?.payload?.reviews) ? pendingGate.payload.reviews : [];
  const reviews: DesignReviewProgress[] = progress?.reviews?.length ? progress.reviews : gateReviews;

  return (
    <div className="disc-design-workspace" data-testid="disc-design-workspace" data-status={status}>
      <section className="disc-design-process" aria-labelledby="disc-design-process-title">
        <div className="disc-design-process-head">
          <div>
            <p className="disc-design-heading" id="disc-design-process-title">设计规格生成过程</p>
            <p className="disc-design-meta">
              第 {progress?.attempt || 1} 次尝试
              {typeof progress?.rework_used === "number" && (
                <> · 定向返修 {progress.rework_used}/{progress.max_rewrites ?? 2}</>
              )}
              {" "}· 阶段状态来自运行快照
            </p>
          </div>
          <span className={`disc-tag ${status === "failed" || status === "blocked" ? "is-over" : status === "unknown" ? "is-muted" : "is-accent"}`}>
            {status === "running" ? "生成中" : status === "awaiting_confirmation" ? "待你确认" : status === "blocked" ? "需要处理" : status === "unknown" ? "状态未知" : "生成失败"}
          </span>
        </div>
        <ol className="disc-design-step-list" aria-label="设计生成步骤">
          {STEPS.map(([key, label], index) => (
            <li key={key} className={`is-${states[key]}`} data-step={key} data-status={states[key]}>
              <span className="disc-design-step-mark" aria-hidden="true">
                {states[key] === "done" ? "✓" : states[key] === "failed" || states[key] === "blocked" ? "!" : index + 1}
              </span>
              <span>{label}</span>
              {key === progress?.step && progress.message && status !== "failed" && status !== "blocked" && (
                <small>{progress.message}</small>
              )}
            </li>
          ))}
        </ol>

        {reviews.length > 0 && (
          <div className="disc-design-live-reviews" aria-label="设计评审结果">
            {reviews.map((review, index) => (
              <section key={`${review.role || review.reviewer}-${index}`} data-review-role={review.role || ""}>
                <div className="disc-design-review-head">
                  <strong>{reviewLabel(review, index)} · {review.score} 分</strong>
                  <span>{review.dimension}</span>
                </div>
                {review.opinions?.length > 0 && (
                  <ul>{review.opinions.map((opinion, opinionIndex) => <li key={opinionIndex}>{String(opinion.text || "")}</li>)}</ul>
                )}
              </section>
            ))}
          </div>
        )}

        {requestError && (
          <div className="disc-design-failure" role="alert" data-testid="disc-design-request-error">
            <strong>设计状态读取或操作失败</strong>
            <p>{requestError}</p>
            <button type="button" className="disc-button-secondary" onClick={() => setReloadKey((value) => value + 1)} disabled={Boolean(busy)}>
              重新读取状态
            </button>
          </div>
        )}
        {pollError && ["running", "blocked", "awaiting_confirmation"].includes(status) && (
          <p role="alert" className="disc-view-error">状态刷新失败：{pollError}；保留最后已知状态并自动重试。</p>
        )}
        {(status === "failed" || status === "blocked") && (
          <div className="disc-design-failure" role="alert" data-testid="disc-design-failure">
            <strong>{status === "blocked" ? "设计评审需要处理" : "设计规格未生成成功"}</strong>
            <p>{failureMessage}</p>
            {failureErrors.length > 0 && failureErrors[0] !== failureMessage && (
              <ul>{failureErrors.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}</ul>
            )}
            {diagnostics.length > 0 && (
              <ul className="disc-design-diagnostics" data-testid="disc-design-diagnostics">
                {diagnostics.map((item, index) => (
                  <li key={`${index}-${item.code || item.message || "diag"}`}>
                    <strong>{item.object || item.code || "设计检查"}</strong>
                    {item.field_path ? <span className="mono"> · {item.field_path}</span> : null}
                    <p>{item.message || item.constraint || "设计检查未通过"}</p>
                    {item.evidence && item.evidence.length > 0 && (
                      <ul>{item.evidence.map((evidence, evidenceIndex) => <li key={`${evidenceIndex}-${evidence}`}>{evidence}</li>)}</ul>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {status === "failed" && (
              <button type="button" className="disc-button-secondary" onClick={retry} disabled={Boolean(busy)}>
                {busy === "retry" ? "正在重新生成…" : "重新生成设计规格"}
              </button>
            )}
            {status === "blocked" && runId && <Link className="disc-button-secondary" to={`/workstation/${runId}`}>去工作台处理</Link>}
          </div>
        )}
        {status === "unknown" && !requestError && <p role="status">正在读取权威设计状态…</p>}
        {status === "running" && (
          <div className="disc-design-running-actions">
            <div className="disc-design-running-copy">
              <p className="disc-design-meta" role="status" data-testid="disc-design-wait">{progress?.message || "正在建立设计运行"}</p>
              <small>仅在任务挂起时使用；已发出的上游请求可能仍计费。</small>
            </div>
            <button type="button" className="disc-button-secondary" onClick={retry} disabled={Boolean(busy)}>
              {busy === "retry" ? "正在重新启动…" : "中断并重试"}
            </button>
          </div>
        )}
      </section>

      {status === "awaiting_confirmation" && pendingGate && (
        <div className="disc-design-review" data-testid="disc-design-review">
          <p className="disc-design-heading">设计规格待你确认</p>
          <ul className="disc-design-modules" aria-label="设计模块">
            {modules.map((module) => (
              <li key={module.code}>
                <span className="mono">{module.code}</span>
                <span className="disc-design-module-name" title={module.responsibility}>{module.name}</span>
              </li>
            ))}
          </ul>
          <p className="disc-design-meta">模块 {modules.length} 个 · 接口 {interfaces.length} 个</p>
          {busy === "reject" ? (
            <p className="disc-spec-waiting" role="status">已驳回，架构师正在按意见重写设计…</p>
          ) : (
            <>
              <label className="disc-design-reject-field">
                <span>驳回意见（驳回时必填）</span>
                <textarea
                  aria-label="设计驳回意见"
                  rows={2}
                  value={rejectReason}
                  onChange={(event) => setRejectReason(event.target.value)}
                  placeholder="写明需要修改的设计问题"
                />
              </label>
              <div className="disc-design-actions">
                <button type="button" className="disc-btn disc-plan-link" onClick={approve} disabled={Boolean(busy)}>批准设计基线</button>
                <button type="button" className="disc-button-secondary" onClick={reject} disabled={Boolean(busy) || !rejectReason.trim()}>驳回重写</button>
              </div>
            </>
          )}
          <button type="button" className="disc-btn" onClick={() => onViewFull(runId)}>查看完整设计与评审</button>
        </div>
      )}
    </div>
  );
}

export default DiscussionDesign;
