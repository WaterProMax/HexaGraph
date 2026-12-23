import { useEffect, useMemo, useState } from "react";
import { Alert, Button, Empty, Input, Modal, Segmented, Switch, Tooltip, message } from "antd";
import {
  ArrowRightOutlined,
  CheckOutlined,
  PauseOutlined,
  PlayCircleOutlined,
  CaretRightOutlined,
  ReloadOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, controlEnabled } from "../api/client";
import type { GrantStatus, RunTask, TaskAssignment } from "../api/types";
import DesignSpecInput from "../components/DesignSpecInput";
import ProjectStorageField from "../components/ProjectStorageField";
import DesignSpecPreview from "../components/DesignSpecPreview";
import { designComposerForced } from "../components/designImportWait";
import TaskGanttChart from "../components/TaskGanttChart";
import PlanningV2Panel from "../components/PlanningV2Panel";
import TaskPlanPreview from "../components/TaskPlanPreview";
import { useRunEvents } from "../hooks/useRunEvents";
import { taskWaitReason } from "../taskWaitReason";
import { TaskDependencyGraph } from "./project/TaskDependencyGraph";
import { TaskAssignmentControl } from "./project/TaskAssignmentControl";
import { TaskAssignmentBoard } from "./project/TaskAssignmentBoard";
import { TaskPicker } from "./project/TaskPicker";
import { mapTasks } from "./project/taskMapping";
import { ApprovedSpecPanel } from "./project/ApprovedSpecPanel";
import { DesignSpecDocument, hasDesignContent } from "./project/discussion/DesignSpecViewer";
import { InputConstraintsPanel } from "./project/InputConstraintsPanel";
import { RunMonitorPanel } from "./project/RunMonitorPanel";
import { TASK_ACTION_GROUPS, TASK_ACTION_LABELS, TASK_STATE_LABELS } from "./project/runMonitor";
import { ProjectMemoryPanel } from "./project/ProjectMemoryPanel";
import { ProjectRepositoryPanel } from "./project/ProjectRepositoryPanel";
import { RevisionInbox, revisionRows } from "./project/rework/RevisionInbox";
import { ProjectAutomationPanel } from "./project/ProjectAutomationPanel";
import { DiscussionReviewPanel } from "./project/DiscussionReviewPanel";
import { DefectList } from "./project/DefectList";
import { ReworkListPanel } from "./project/rework/ReworkListPanel";
import { ReworkDetailPanel } from "./project/rework/ReworkDetailPanel";
import { agentRevisionReason, ReworkDecisionPanel } from "./project/rework/ReworkDecisionPanel";
import { UpstreamRepairPanel } from "./project/rework/UpstreamRepairPanel";
import { ReworkPlanActions, ReworkPlanPanel, scopedReview } from "./project/rework/ReworkPlanPanel";
import { TaskRevisionEditor, type TaskRevisionEdit } from "./project/rework/TaskRevisionEditor";
import { ReworkImpactPanel } from "./project/rework/ReworkImpactPanel";
import { feedbackEdgesFromProblems, highlightFromImpact, reviewProblemForGate } from "./project/rework/reworkProjection";
import { AgentEvaluationPanel } from "./project/AgentEvaluationPanel";
import { RequirementTracePanel } from "./project/RequirementTracePanel";
import { RunEventTimeline } from "./project/RunEventTimeline";
import { buildTeamMembers, defaultActor } from "./project/teamMembers";
import { isStaticProjectId, isStaticRunId, loadStaticSnapshot } from "../static/staticProject";
import { WorkstationLayoutControls, WorkstationSplitter, LEFT_PANEL_ID } from "../components/WorkstationSplitter";
import { useWorkstationLayout } from "../workstationLayout";
import {
  buildMainGraph,
  buildStageOverview,
  buildWorkstationItems,
  emptyGraphNotice,
  runStatusLine,
  shouldCollapseEarlyPhases,
  stageStateLabel,
  stageStripDisplay,
  STATUS_META,
  taskErrorCount,
} from "../workstationGraph";
import {
  autoAdvanceAllowed,
  gateActionsLocked,
  isDesignImporting,
  pauseResumeEnabled,
  pauseResumeKind,
  provenanceMarks,
  scheduleEnabled,
  scheduleNoticeText,
} from "./workstationControls";

const DEFAULT_IDEA = "做一个帮同学在期末周找到有空位自习室的小程序。";

/**
 * The workbench surface separates workflow views from project repository records. The six
 * project-page tabs (详情 / 任务派发 / 执行监控 / Agent 评测 / 活动 / 任务图) were
 * folded into these: 任务图 is absorbed by 流程图, 详情 by 任务, 任务派发 by 派发,
 * 执行监控 + 评测 + 活动 by 执行, and 规格产物 is replaced by readable 规格.
 */
export const WORKSTATION_TABS = ["graph", "spec", "task", "assign", "exec", "repository"] as const;
export type WorkstationTab = (typeof WORKSTATION_TABS)[number];

export const WORKSTATION_TAB_LABELS: Record<WorkstationTab, string> = {
  graph: "流程图",
  spec: "规格",
  task: "任务",
  assign: "派发",
  exec: "执行",
  repository: "文件与 Git",
};

/**
 * 旧 ?view=architecture 或 ?view=spec#architecture 深链接（侧栏、聊天、外部收藏）
 * 仍落到规格栏设计节。Only the canonical key is ever written back to the URL.
 */
const VIEW_ALIASES: Record<string, WorkstationTab> = {
  graph: "graph",
  spec: "spec",
  task: "task",
  assign: "assign",
  exec: "exec",
  repository: "repository",
  // 早先的 /workstation 六芯片
  plan: "task",
  details: "task",
  specs: "spec",
  architecture: "spec",
  activity: "exec",
  // 项目页旧内页（避免外部收藏失效）
  monitor: "exec",
  evaluation: "exec",
};

export function resolveWorkstationView(view: string | null | undefined): WorkstationTab {
  if (!view) return "graph";
  return VIEW_ALIASES[view] ?? "graph";
}

const PIPELINE = ["想法", "讨论", "方案", "评审", "SPEC", "DESIGN", "PLAN", "执行", "验收"];

function readRunSelection(key: string): string | null {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeRunSelection(key: string, problemId: string | null): void {
  try {
    if (problemId) sessionStorage.setItem(key, problemId);
    else sessionStorage.removeItem(key);
  } catch {
    // sessionStorage is optional; in-memory selection still works
  }
}

export default function Workstation() {
  const { id: routeRunId } = useParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const routeBase = "/workstation";

  const [projectName, setProjectName] = useState("自习室空位查询小程序");
  const [storageDirectory, setStorageDirectory] = useState("");
  const [ideaInput, setIdeaInput] = useState(DEFAULT_IDEA);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [controlReason, setControlReason] = useState("");
  const [gateReason, setGateReason] = useState("");
  const [supplementText, setSupplementText] = useState("");
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();
  const activeTab = resolveWorkstationView(searchParams.get("view"));
  function setActiveTab(tab: WorkstationTab) {
    if (tab === activeTab) return;
    setSearchParams((params) => {
      const next = new URLSearchParams(params);
      if (tab === "graph") next.delete("view");
      else next.set("view", tab);
      return next;
    }, { replace: true });
  }
  const [autoAdvance, setAutoAdvance] = useState(false);
  const [flowMode, setFlowMode] = useState<"idea" | "design">(routeRunId === "new-design" ? "design" : "idea");
  const [designResult, setDesignResult] = useState<any>(null);
  const [sessionProjectId, setSessionProjectId] = useState<string | undefined>();
  const [openedPackage, setOpenedPackage] = useState<string | null>(null);
  // Optimistic echo of a successful dispatch write; replaced by server data on the next poll.
  const [assignmentOverrides, setAssignmentOverrides] = useState<
    Record<string, { assignment: TaskAssignment | null; revision: number }>
  >({});
  const layout = useWorkstationLayout(activeTab === "assign" || activeTab === "repository");
  const [editSourceSignal, setEditSourceSignal] = useState(0);
  // In-memory note on the 任务 tab: never persisted, never part of task context.
  const [taskNote, setTaskNote] = useState("");
  const [eventTaskFilter, setEventTaskFilter] = useState("");

  // 旧 ?view=architecture 或 ?view=spec#architecture 深链接仍落到规格栏的设计规格。
  useEffect(() => {
    if (activeTab !== "spec" || (location.hash !== "#architecture" && location.hash !== "#design-spec")) return;
    document.getElementById("design-spec")?.scrollIntoView?.({ block: "start", behavior: "smooth" });
  }, [activeTab, location.hash]);

  const { data: runsList } = useQuery({
    queryKey: ["runs"],
    queryFn: api.runs,
    refetchInterval: 3000,
  });

  const availableRuns = useMemo(
    () => (Array.isArray(runsList) ? runsList : []),
    [runsList],
  );

  const activeRunId = useMemo(() => {
    if (routeRunId === "new" || routeRunId === "new-design") return undefined;
    if (routeRunId) return routeRunId;
    if (!Array.isArray(availableRuns)) return undefined;
    // Default to a run this build can still operate. Retired DeepSeek snapshots stay
    // reachable from the sidebar/selector but must not take over the main workbench.
    const operable = availableRuns.filter(
      (item: any) => !(item.read_only || item.provenance?.mode === "deepseek"),
    );
    return operable.length > 0 ? operable[operable.length - 1].id : undefined;
  }, [routeRunId, availableRuns]);

  const {
    data: run,
    isPending: runPending,
    isError: runQueryFailed,
    error: runQueryError,
  } = useQuery({
    queryKey: ["run", activeRunId],
    queryFn: () => api.run(activeRunId!),
    enabled: !!activeRunId,
    refetchInterval: 2000,
  });

  const { data: projectList } = useQuery({
    queryKey: ["projects"],
    queryFn: () => api.projects(true),
    staleTime: 30_000,
  });

  const summaryTitle = useMemo(() => {
    const items = Array.isArray(projectList) ? projectList : [];
    const match = items.find((project: any) => project.id === run?.project_id);
    return match?.name || "未命名项目";
  }, [projectList, run?.project_id]);

  const { data: artifacts, isPending: artifactsPending, isError: artifactsFailed } = useQuery({
    queryKey: ["arts", activeRunId],
    queryFn: () => api.artifacts(activeRunId!),
    enabled: !!activeRunId,
    refetchInterval: 2500,
  });

  const { data: tasks } = useQuery({
    queryKey: ["tasks", activeRunId],
    queryFn: () => api.tasks(activeRunId!),
    enabled: !!activeRunId,
    refetchInterval: 2000,
  });

  const assignmentUsage = useQuery({
    queryKey: ["assignment-usage", activeRunId],
    queryFn: () => api.monitor(activeRunId!),
    enabled: !!activeRunId && activeTab === "assign",
    refetchInterval: activeTab === "assign" && !isStaticRunId(activeRunId) ? 2000 : false,
    retry: false,
  });

  const { data: planSchedule } = useQuery({
    queryKey: ["plan-schedule", activeRunId],
    queryFn: () => api.planSchedule(activeRunId!),
    enabled: !!activeRunId,
    refetchInterval: 2500,
  });

  // Dispatch needs the run's project members and the bot directory (same data as
  // the project board). Static runs read the snapshot bots and stay read-only.
  const projectId = run?.project_id ? String(run.project_id) : undefined;
  const staticReadOnly = isStaticRunId(activeRunId) || isStaticProjectId(projectId || "");

  const { data: membershipRes } = useQuery({
    queryKey: ["memberships", projectId],
    queryFn: () => api.memberships(projectId!),
    enabled: !!projectId,
  });

  const { data: botRes } = useQuery({
    queryKey: ["bots", staticReadOnly ? "static" : "live"],
    queryFn: () =>
      staticReadOnly ? loadStaticSnapshot().then((snap) => snap.bots) : api.bots(),
    enabled: !!projectId,
  });

  const teamMembers = useMemo(() => buildTeamMembers(membershipRes, botRes), [membershipRes, botRes]);
  const actorBotId = defaultActor(teamMembers);
  const actorIsLeader = Boolean(teamMembers.find((member) => member.bot_id === actorBotId)?.is_leader);
  const bots = useMemo(() => (Array.isArray(botRes?.items) ? botRes.items : []), [botRes]);

  // Read-only context for the 规格 / 执行 tabs. Each read degrades to empty
  // instead of blanking the workbench, mirroring the old project page.
  const { data: sessionRes } = useQuery({
    queryKey: ["workstation-sessions", projectId, actorBotId],
    queryFn: () => api.discussionSessions(projectId!, actorBotId!),
    enabled: !!projectId && !!actorBotId,
    retry: false,
  });
  const sessions = useMemo(
    () => (Array.isArray(sessionRes?.items) ? sessionRes.items : []),
    [sessionRes],
  );

  const { data: grantRes } = useQuery({
    queryKey: ["workstation-grants", activeRunId],
    queryFn: () => api.executionGrants(activeRunId!),
    enabled: !!activeRunId,
    retry: false,
  });
  const grantStatus = useMemo(() => {
    const items = Array.isArray(grantRes?.items) ? grantRes.items : [];
    const active = items[items.length - 1];
    return active?.status as GrantStatus | undefined;
  }, [grantRes]);
  const grantErrorCategory = grantStatus === "stale" ? "baseline_stale" : null;

  const { data: defectRes } = useQuery({
    queryKey: ["workstation-defects", activeRunId, actorBotId],
    queryFn: () => api.defects(activeRunId!, actorBotId!),
    enabled: !!activeRunId && !!actorBotId,
    retry: false,
  });
  const defects = useMemo(
    () => (Array.isArray(defectRes?.items) ? defectRes.items : []),
    [defectRes],
  );

  const { data: reworkRes, refetch: refetchReworks } = useQuery({
    queryKey: ["workstation-reworks", activeRunId],
    queryFn: () => api.reworks(activeRunId!),
    enabled: !!activeRunId,
    retry: false,
  });
  const reworkProblems = useMemo(
    () => (Array.isArray(reworkRes?.items) ? reworkRes.items : []),
    [reworkRes],
  );
  const reworkSelectionKey = `hexagraph:rework:selected:${activeRunId || ""}`;
  const [selectedProblemId, setSelectedProblemId] = useState<string | null>(() =>
    readRunSelection(reworkSelectionKey),
  );
  const selectProblem = (problemId: string | null) => {
    // Persist at the moment of selection.  A separate save effect would run
    // before the run-key load effect and copy the previous run's selection
    // into the new run's slot when switching runs.
    writeRunSelection(reworkSelectionKey, problemId);
    setSelectedProblemId(problemId);
  };
  const [reworkError, setReworkError] = useState<string | null>(null);
  const [verificationAuthorizationRequired, setVerificationAuthorizationRequired] = useState(false);
  const [verificationAuthorizationScope, setVerificationAuthorizationScope] = useState<any>(null);
  const [showFeedback, setShowFeedback] = useState(true);
  const [reworkBusy, setReworkBusy] = useState(false);
  const [revisionDialog, setRevisionDialog] = useState<{ runId: string; problemId: string | null } | null>(null);
  const [revisionLookupError, setRevisionLookupError] = useState<string | null>(null);
  const [executionConfirmation, setExecutionConfirmation] = useState<{ runId: string; nonce: number; planHash?: string } | undefined>();
  const revisionDialogOpen = Boolean(activeRunId && revisionDialog?.runId === activeRunId);
  const selectedProblem = useMemo(
    () => reworkProblems.find((problem: any) => problem.problem_id === selectedProblemId) || null,
    [reworkProblems, selectedProblemId],
  );
  const { data: reworkDetail, refetch: refetchReworkDetail } = useQuery({
    queryKey: ["workstation-rework-detail", selectedProblemId],
    queryFn: () => api.rework(selectedProblemId!),
    enabled: !!selectedProblemId,
    retry: false,
  });
  const { data: reworkPreview } = useQuery({
    queryKey: ["workstation-rework-preview", selectedProblemId, selectedProblem?.revision, run?.revision],
    queryFn: () => api.reworkPreview(selectedProblemId!),
    enabled: !!selectedProblemId && ["reported", "diagnosing", "needs_triage", "needs_decision", "planned"].includes(selectedProblem?.workflow_state || ""),
    refetchInterval: query => ["waiting", "running"].includes(query.state.data?.generation_request?.status || "") ? 1000 : false,
    retry: false,
  });
  const revisionDialogQuery = useQuery({
    queryKey: ["workstation-local-revision", activeRunId, revisionDialog?.problemId, run?.revision],
    queryFn: () => api.reworkPreview(revisionDialog!.problemId!),
    enabled: revisionDialogOpen && !!revisionDialog?.problemId,
    refetchInterval: query => ["waiting", "running"].includes(query.state.data?.generation_request?.status || "") ? 1000 : false,
    retry: false,
  });
  const reworkFeedbackEdges = useMemo(
    () =>
      feedbackEdgesFromProblems(reworkProblems)
        .filter((edge: any) => edge.source_ref.kind === "task")
        .map((edge: any) => {
          const source = edge.source_ref.id as string;
          const targetKnown = edge.target_ref.kind === "task";
          return {
            id: edge.id,
            source,
            // A non-task target is shown as a controlled badge on the source
            // node; no guessed dependency edge is drawn.
            target: targetKnown ? edge.target_ref.id : source,
            problemId: edge.problem_id,
            label: targetKnown ? edge.label : `待诊断 ${edge.target_ref.kind}:${edge.target_ref.id}`,
            state: edge.state,
          };
        }),
    [reworkProblems],
  );
  const reworkHighlight = useMemo(
    () => highlightFromImpact((reworkPreview as any)?.impact || selectedProblem?.route_plan?.impact),
    [reworkPreview, selectedProblem],
  );
  useEffect(() => {
    setSelectedProblemId(readRunSelection(reworkSelectionKey));
  }, [reworkSelectionKey]);
  // Local human owner identity; never forward a Bot id as X-Actor.
  const reworkActor = "owner";
  const refreshRework = async () => {
    await refetchReworks();
    if (selectedProblemId) await refetchReworkDetail();
    await qc.invalidateQueries({ queryKey: ["workstation-rework-preview"] });
    await qc.invalidateQueries({ queryKey: ["workstation-local-revision"] });
  };
  const runReworkCommand = async (command: () => Promise<unknown>) => {
    setReworkBusy(true);
    setReworkError(null);
    try {
      await command();
      await refreshRework();
      return true;
    } catch (error: any) {
      setReworkError(error?.message || "操作失败");
      if (error?.status === 409) await refreshRework();
      return false;
    } finally {
      setReworkBusy(false);
    }
  };
  const approvePlanRevision = (gateId: string, revision: number, carryCredits?: boolean) => void runReworkCommand(async () => {
    await api.resolveGate(gateId, "approve", { reason: "人工审查并确认任务计划修订差异", ...(carryCredits ? { carry_task_credits: true } : {}) }, revision);
    qc.setQueriesData({ queryKey: ["workstation-local-revision", activeRunId] }, (previous: any) =>
      previous?.candidate?.gate_id === gateId ? { ...previous, candidate: { ...previous.candidate, status: "adopted", gate_status: "approved" } } : previous);
    const others = (run?.gates || []).filter((gate: any) => gate.status === "pending" && gate.id !== gateId);
    message.success(others.length ? "本次计划已批准。还有 " + others.length + " 项待确认，请继续处理。"
      : "审批成功，新计划已生效。下一步请确认恢复执行。");
    refreshAll();
  });
  const continueAfterRevision = () => {
    if (!activeRunId) return;
    setRevisionDialog(null);
    setExecutionConfirmation(previous => ({ runId: activeRunId, nonce: (previous?.nonce || 0) + 1, planHash: run?.plan_hash }));
  };

  const submitTaskRevision = async (patches: TaskRevisionEdit[], selectedGapTasks: string[], reason: string) => {
    const problem = revisionDialogQuery.data?.problem;
    if (!problem) throw new Error("当前问题尚未加载，请刷新后重试");
    setReworkBusy(true);
    setReworkError(null);
    try {
      await api.decideRework(problem.problem_id, {
        decision: "approve", reason, expected_revision: problem.revision,
        task_revision_patches: patches, selected_gap_tasks: selectedGapTasks,
      }, reworkActor);
      message.success("修订任务卡已提交，候选已生成，请核对差异。尚未批准或启动。");
      refreshAll();
      await refreshRework();
      await revisionDialogQuery.refetch();
    } catch (error: any) {
      const detail = error?.message || "生成修订计划候选失败";
      setReworkError(detail);
      throw new Error(detail);
    } finally {
      setReworkBusy(false);
    }
  };
  const showTaskRevisionEditor = revisionDialogQuery.data?.plan?.route === "plan_rework"
    && Boolean(revisionDialogQuery.data?.revision_options)
    && !["pending", "adopted"].includes(revisionDialogQuery.data?.candidate?.status || "")
    && !["waiting", "running"].includes(revisionDialogQuery.data?.generation_request?.status || "");
  const proposeUpstream = async (proposal: unknown, problemId: string) => {
    if (!activeRunId || reworkBusy) return;
    setReworkBusy(true);
    setReworkError(null);
    try {
      await api.proposeTaskRevision(activeRunId, proposal);
      setRevisionLookupError(null);
      refreshAll();
      await refreshRework();
      setRevisionDialog({ runId: activeRunId, problemId });
      message.success("补修候选已生成，请核对差异。尚未批准或启动。");
    } finally {
      setReworkBusy(false);
    }
  };
  const upstreamProps = {
    run, busy: reworkBusy, tasks: Array.isArray(tasks) ? tasks : [],
    contracts: artifacts?.design?.interfaces || [], onSubmit: proposeUpstream,
  };
  const reviewSessionId = sessions[0]?.session_id;
  const { data: reviewRes } = useQuery({
    queryKey: ["workstation-reviews", reviewSessionId, actorBotId],
    queryFn: () => api.discussionReviews(reviewSessionId!, actorBotId!),
    enabled: !!reviewSessionId && !!actorBotId,
    retry: false,
  });
  const ballots = useMemo(
    () => (Array.isArray(reviewRes?.items) ? reviewRes.items : []),
    [reviewRes],
  );
  const dissentItems = useMemo(
    () => ballots.flatMap((ballot: any) => (Array.isArray(ballot.dissent_items) ? ballot.dissent_items : [])),
    [ballots],
  );

  const { data: health } = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    refetchInterval: 15000,
    retry: false,
  });

  const refreshAll = () => {
    qc.invalidateQueries({ queryKey: ["runs"] });
    if (activeRunId) {
      qc.invalidateQueries({ queryKey: ["run", activeRunId] });
      qc.invalidateQueries({ queryKey: ["arts", activeRunId] });
      qc.invalidateQueries({ queryKey: ["tasks", activeRunId] });
    }
  };

  const {
    events,
    connection: eventConnection,
    connectionError: eventConnectionError,
    reconnect: reconnectEvents,
  } = useRunEvents(activeRunId, refreshAll);

  const reworkEventToken = useMemo(
    () =>
      events
        .filter((event: any) => String(event.kind || "").startsWith("rework.") || event.kind === "gate.created" || event.kind === "automation.state_changed")
        .map((event: any) => `${event.seq ?? ""}:${event.kind ?? ""}`)
        .join("|"),
    [events],
  );
  useEffect(() => {
    if (!reworkEventToken) return;
    void refetchReworks();
    if (selectedProblemId) void refetchReworkDetail();
  }, [reworkEventToken, refetchReworkDetail, refetchReworks, selectedProblemId]);
  useEffect(() => {
    if (eventConnection === "live") void refetchReworks();
  }, [eventConnection, refetchReworks]);

  const startRunMut = useMutation({
    mutationFn: async (opts: { autoToExec?: boolean }) => {
      const pName = projectName.trim() || "Workstation Project";
      const idea = ideaInput.trim() || DEFAULT_IDEA;
      const proj = await api.createProject(pName, "", storageDirectory.trim());
      const created = await api.createRun(proj.id, idea);
      let currentRunId: string = created.run.id;

      if (opts.autoToExec) {
        for (let step = 0; step < 8; step++) {
          const r = await api.run(currentRunId);
          const pendingGate = [...(r.gates || [])].reverse().find((g: any) => g.status === "pending");
          if (!pendingGate || ["文档检查失败", "PLAN基线确认", "重排提案"].includes(pendingGate.kind)) break;
          await api.resolveGate(pendingGate.id, "approve", { reason: "Workstation 一键推进基线确认" });
        }
      }
      return currentRunId;
    },
    onSuccess: (newRunId) => {
      message.success(`运行已启动: ${newRunId.slice(0, 8)}`);
      qc.invalidateQueries({ queryKey: ["runs"] });
      nav(`${routeBase}/${newRunId}`);
    },
    onError: (err: any) => {
      message.error(`启动失败: ${err?.message || String(err)}`);
    },
  });

  const pendingGate = useMemo(
    () => [...(run?.gates || [])].reverse().find((g: any) => g.status === "pending"),
    [run?.gates],
  );
  const localRevisionCandidate = pendingGate?.payload?.candidate_id
    ? artifacts?.workflow_candidates?.[pendingGate.payload.candidate_id]
    : null;
  const reviewTaskProblem = pendingGate ? reviewProblemForGate(reworkProblems, pendingGate.payload || {},
    localRevisionCandidate?.mode === "task_revision" ? localRevisionCandidate.rework_problem_id : undefined) : undefined;
  const inboxRows = revisionRows(run?.gates || [], reworkProblems, Array.isArray(tasks) ? tasks : []);
  const openRevisionDialog = async (selectedId?: string) => {
    if (!activeRunId || (!pendingGate && !selectedId)) return;
    // A task can fail again while its previous approval remains cached.
    const knownProblemId = selectedId || pendingGate?.payload?.problem_id || localRevisionCandidate?.rework_problem_id
      || (pendingGate?.payload?.local_revision_required ? null : reviewTaskProblem?.problem_id);
    setRevisionDialog({ runId: activeRunId, problemId: knownProblemId || null });
    setRevisionLookupError(null);
    setReworkError(null);
    setActiveTab("exec");
    try {
      let problemId = knownProblemId;
      if (!problemId && pendingGate) {
        const result = await refetchReworks();
        if (result.isError) throw result.error;
        const fresh = reviewProblemForGate(result.data?.items || [], pendingGate.payload || {},
          localRevisionCandidate?.mode === "task_revision" ? localRevisionCandidate.rework_problem_id : undefined);
        if (pendingGate.payload?.local_revision_required && fresh?.baseline_hashes?.PLAN && run?.plan_hash
            && fresh.baseline_hashes.PLAN !== run.plan_hash) throw new Error("正在同步本轮修订，请重试读取。");
        problemId = fresh?.problem_id;
      }
      if (!problemId) throw new Error("没有找到此关卡关联的返工问题，请刷新运行状态后重试。");
      selectProblem(problemId);
      setRevisionDialog({ runId: activeRunId, problemId });
    } catch (error: any) {
      setRevisionLookupError(error?.message || "无法定位局部修订，请重试。");
    }
  };

  const designView = designResult && designResult.run_id === activeRunId ? designResult : null;
  const isDesignRun = run?.origin === "design_spec";
  const importingDesign = isDesignImporting({
    artifactStatus: artifacts?.design_input_status,
    inFlight: designResult,
    activeRunId,
  });
  const waitingForRun = Boolean(activeRunId) && runPending && !run;
  const composerMode: "idea" | "design" = designComposerForced(artifacts, run) && flowMode === "idea"
    ? "design"
    : flowMode;
  const legacyRetired = Boolean(run?.read_only || run?.provenance?.mode === "deepseek");
  const showDesignPreview = Boolean(
    activeRunId && (isDesignRun || designView || artifacts?.design_input_status),
  );
  const designProjectId = run?.project_id || sessionProjectId || searchParams.get("projectId") || undefined;
  const controlOpts = { importing: importingDesign, statusQueryFailed: runQueryFailed };
  const runPauseKind = legacyRetired ? null : pauseResumeKind(run);
  const runPauseEnabled = !legacyRetired && pauseResumeEnabled(run, controlOpts);
  const canSchedule = !legacyRetired && scheduleEnabled(run, controlOpts);
  const scheduleMode = health?.schedule_mode;
  // Existing idea/discussion runs already carry their input; only new runs and
  // design-spec runs (which support source editing) need the composer.
  const showComposer = !activeRunId || isDesignRun || legacyRetired;

  const handleDesignCreated = (result: any) => {
    if (result?.project_id) setSessionProjectId(result.project_id);
    setDesignResult(result);
    qc.invalidateQueries({ queryKey: ["runs"] });
    if (result?.run_id) {
      qc.invalidateQueries({ queryKey: ["arts", result.run_id] });
      qc.invalidateQueries({ queryKey: ["run", result.run_id] });
    }
    setSelectedId(null);
    setActiveTab("graph");
    if (result?.run_id && result.run_id !== routeRunId) nav(`${routeBase}/${result.run_id}`);
  };

  const isPlanningV2Gate = pendingGate?.kind === "PLAN基线确认" && pendingGate.payload?.planning_version === 2;
  const freezeConflict = useMemo(() => {
    const candidates = [
      pendingGate?.payload?.freeze_conflict,
      pendingGate?.payload?.planning_v2?.freeze_conflict,
      artifacts?.planning_v2?.freeze_conflict,
    ];
    return candidates.find((item: any) => item && item.active) || null;
  }, [pendingGate, artifacts]);

  const resolveGateMut = useMutation({
    mutationFn: async ({ decision, freezeAction }: { decision: "approve" | "reject"; freezeAction?: string }) => {
      if (!pendingGate) throw new Error("没有待确认关卡");
      if (decision === "approve" && pendingGate.kind === "PLAN基线确认" && !pendingGate.payload?.candidate_id && pendingGate.payload?.planning_version !== 2 && !isDesignRun) {
        throw new Error("请使用“批准并自动执行”确认本次执行范围");
      }
      const payload: Record<string, any> = {};
      if (gateReason.trim()) payload.reason = gateReason.trim();
      if (pendingGate.kind === "想法补充" && supplementText.trim()) {
        payload.text = supplementText.trim();
      }
      if (freezeAction) payload.freeze_action = freezeAction;
      if (pendingGate.payload?.delivery_repair || freezeAction) return api.resolveGate(pendingGate.id, decision, payload, run.revision);
      return api.resolveGate(pendingGate.id, decision, payload);
    },
    onSuccess: (data, vars) => {
      if (data?.status === "paused") {
        message.success("项目已暂停，规划冻结冲突待处理");
      } else if (data?.status === "need_human" && vars.freezeAction === "replan_current_config") {
        message.success("已按当前配置重新规划，请审查新的计划");
      } else if (data?.status === "rewrite_failed") {
        const errors = Array.isArray(data.errors) ? data.errors.join("；") : "";
        message.error(`变更已批准，但文档重写失败${errors ? `：${errors}` : "，请查看运行状态并重试"}`);
      } else if (data?.status === "awaiting_baseline_reapproval") {
        message.success("变更已批准，更新后的文档等待基线确认");
      } else {
        message.success(
          vars.decision === "approve"
            ? pendingGate?.kind === "文档检查失败" ? "重试已完成，请查看最新关卡" : "已批准并推进"
            : "已驳回",
        );
      }
      setGateReason("");
      setSupplementText("");
      refreshAll();
    },
    onError: (err: any) => {
      const errorText = err?.message || String(err);
      message.error(`关卡处理失败: ${errorText}`);
      if (errorText.includes("冻结") || errorText.includes("策略限制")) refreshAll();
    },
  });

  const scheduleMut = useMutation({
    mutationFn: () => api.schedule(activeRunId!),
    onSuccess: (res) => {
      const started = res?.started || [];
      message.success(started.length ? `已调度执行任务: ${started.join(", ")}` : "本轮调度完成");
      refreshAll();
    },
    onError: (err: any) => {
      message.error(`调度失败: ${err?.message || String(err)}`);
    },
  });

  const acceptMut = useMutation({
    mutationFn: () => api.accept(activeRunId!),
    onSuccess: () => {
      message.success("已触发生成验收报告与验收确认关卡");
      refreshAll();
    },
    onError: (err: any) => {
      message.error(`验收触发失败: ${err?.message || String(err)}`);
    },
  });

  const controlMut = useMutation({
    mutationFn: ({ code, action, revision }: { code: string; action: string; revision: number }) =>
      api.control(code, action, revision, controlReason),
    onSuccess: (_, vars) => {
      message.success(`任务 ${vars.code} 执行动作 ${vars.action} 成功`);
      refreshAll();
    },
    onError: (err: any) => {
      message.error(`任务控制失败: ${err?.message || String(err)}`);
    },
  });

  const runCtrlMut = useMutation({
    mutationFn: (action: "pause" | "resume" | "terminate") => {
      if (!activeRunId) return Promise.reject(new Error("没有运行"));
      if (action === "pause") return api.pauseRun(activeRunId);
      if (action === "resume") return api.resumeRun(activeRunId);
      return api.terminate(activeRunId);
    },
    onSuccess: (_data, action) => {
      const ok = { pause: "已暂停", resume: "已恢复", terminate: "已终止" };
      message.success(ok[action] || "操作成功");
      refreshAll();
    },
    onError: (err: any, action) => {
      const fail = { pause: "暂停失败", resume: "恢复失败", terminate: "终止失败" };
      message.error(`${fail[action] || "操作失败"}: ${err?.message || String(err)}`);
    },
  });

  const gatesLocked = gateActionsLocked({
    resolving: resolveGateMut.isPending,
    importing: importingDesign,
    statusQueryFailed: runQueryFailed,
  });

  const autoAdvanceActive = autoAdvance && !legacyRetired && !run?.automation;
  useEffect(() => {
    if (!activeRunId || !run) return;
    if (
      pendingGate?.kind === "文档检查失败" ||
      pendingGate?.kind === "重排提案" ||
      pendingGate?.payload?.delivery_repair ||
      (pendingGate?.kind === "PLAN基线确认" && (!pendingGate.payload?.candidate_id || pendingGate.payload?.planning_version === 2)) ||
      !autoAdvanceAllowed({
        autoAdvance: autoAdvanceActive,
        hasPendingGate: Boolean(pendingGate),
        gatesLocked,
      })
    ) {
      return;
    }
    const timer = setTimeout(() => {
      resolveGateMut.mutate({ decision: "approve" });
    }, 600);
    return () => clearTimeout(timer);
  }, [autoAdvanceActive, activeRunId, run, pendingGate, gatesLocked]);

  const effectiveTasks = useMemo(
    () =>
      (Array.isArray(tasks) ? tasks : []).map((task: any) => {
        const override = assignmentOverrides[task.code];
        if (!override) return task;
        const revision = Number(task.revision ?? 0);
        // Server data wins as soon as it catches up with the optimistic revision.
        if (revision >= override.revision) return task;
        return { ...task, assignment: override.assignment, revision: override.revision };
      }),
    [tasks, assignmentOverrides],
  );

  // Shared mapping for the 任务 / 派发 / 执行 tabs: the same card fields the
  // project page used to show, without inventing states.
  const mappedTasks = useMemo(() => mapTasks(effectiveTasks as any), [effectiveTasks]);

  useEffect(() => {
    setAssignmentOverrides({});
  }, [activeRunId]);

  const { phases, allItems, workPackages } = useMemo(
    () => buildWorkstationItems({ run, artifacts, tasks: effectiveTasks, pendingGate, isDesignRun }),
    [run, artifacts, effectiveTasks, pendingGate, isDesignRun],
  );
  const overview = useMemo(() => buildStageOverview(allItems, run), [allItems, run]);
  const mainGraph = useMemo(
    () => buildMainGraph(allItems, workPackages, openedPackage),
    [allItems, workPackages, openedPackage],
  );
  const openedPackageItem = workPackages.find((item) => item.id === openedPackage);

  useEffect(() => {
    setOpenedPackage(null);
  }, [activeRunId]);

  useEffect(() => {
    if (openedPackage && !workPackages.some((item) => item.id === openedPackage)) {
      setOpenedPackage(null);
    }
  }, [workPackages, openedPackage]);

  const progressItems = allItems.filter((i) => i.status !== "skipped");
  const completedCount = progressItems.filter((i) => i.status === "completed").length;
  const totalCount = progressItems.length || 1;
  const overallPercent = run ? Math.round((completedCount / totalCount) * 100) : 0;

  const selectedItem = useMemo(
    () => allItems.find((i) => i.id === selectedId) || mainGraph.items[0] || allItems[0] || null,
    [allItems, mainGraph, selectedId],
  );

  // v5：有 PLAN 且 Phase 1/2 全部 completed/skipped 时，列表早期组默认收起。
  // 只改列表渲染；allItems/进度/主图/selectedItem 口径不变。
  const collapseEarlyPhases = shouldCollapseEarlyPhases(phases, artifacts);
  const earlyPhases = phases.filter((p) => p.key === "phase1" || p.key === "phase2");
  const laterPhases = phases.filter((p) => p.key !== "phase1" && p.key !== "phase2");
  const earlyGroupSelected = selectedItem?.phaseKey === "phase1" || selectedItem?.phaseKey === "phase2";
  // v7：阶段条前缀收短只问纯函数，不在 UI 重写下标规则。
  const stageDisplay = stageStripDisplay(overview, collapseEarlyPhases);
  // v8：执行段带需要处理的开发任务数（原状态行同一口径）。
  const errorTaskCount = taskErrorCount(allItems);
  const renderPhase = (phase: (typeof phases)[number]) => {
    const countable = phase.items.filter((i) => i.status !== "skipped");
    const doneCnt = countable.filter((i) => i.status === "completed").length;
    return (
      <section className="phase glass-panel" key={phase.key} aria-labelledby={`${phase.key}-heading`}>
        <div className="phase-head">
          <span className="phase-no">{phase.no}</span>
          <h3 className="phase-title" id={`${phase.key}-heading`}>{phase.title}</h3>
          <span className="phase-pct">
            {doneCnt}/{countable.length || phase.items.length}
          </span>
        </div>
        <div className="phase-items">
        {phase.items.length === 0 && <div className="phase-empty">尚无条目</div>}
        {phase.items.map((item) => (
          <button
            type="button"
            key={item.id}
            className={`row ${selectedItem?.id === item.id ? "active" : ""}`}
            aria-pressed={selectedItem?.id === item.id}
            data-status={item.status}
            onClick={() => {
              setSelectedId(item.id);
              if (item.kind === "task" && item.parent) setOpenedPackage(item.parent);
            }}
          >
            <span className={`dot ${item.status}`} aria-hidden="true" />
            <span className="row-main">
              <span className="row-title">
                <span className="code">{item.code}</span>
                <span className="text" title={item.title}>
                  {item.title}
                </span>
              </span>
              {item.subtitle && (
                <span className="row-sub" title={item.subtitle}>
                  {item.subtitle}
                </span>
              )}
            </span>
          </button>
        ))}
        </div>
      </section>
    );
  };

  const designImportStatus: string | undefined = artifacts?.design_input_status;
  const emptyNotice = emptyGraphNotice({ run, designImportStatus, importing: importingDesign, isDesignRun });
  const statusLine = runStatusLine({
    run,
    artifacts,
    pendingGate,
    importing: importingDesign,
    queryFailed: runQueryFailed,
    allItems,
    isDesignRun,
  });
  const modeBadge = legacyRetired
    ? "已下线 · 只读"
    : isDesignRun || composerMode === "design"
      ? "设计规格"
      : "完整流程";
  const graphCaption = workPackages.length > 0
    ? openedPackage
      ? `${openedPackageItem?.title || openedPackage} · ${mainGraph.items.length} 个子任务`
      : `工作包 · ${workPackages.length} 个`
    : mainGraph.kind === "tasks"
      ? `任务依赖图 · ${mainGraph.items.length} 个任务`
      : mainGraph.kind === "modules"
        ? `设计模块 · ${mainGraph.items.length} 个（${mainGraph.edges.length ? "仅属于 DESIGN" : "未声明模块依赖"}）`
        : "暂无可展示的图";

  const hasReadyTasks = useMemo(
    () => (tasks || []).some((t: any) => t.state === "ready" || t.state === "stale"),
    [tasks],
  );

  const taskByCode = useMemo(
    () => new Map<string, any>(effectiveTasks.map((t: any) => [t.code, t])),
    [effectiveTasks],
  );

  // Only real task nodes carry dispatch data; packages/stages/modules keep the
  // badge hidden (`undefined`), while task nodes show the assignee or 未派发.
  // A plan-only task with no runtime row has no assignment data yet, so it also
  // stays `undefined` instead of pretending to be unassigned.
  const graphItems = useMemo(
    () =>
      mainGraph.items.map((item) => {
        if (item.kind !== "task") return item;
        const runtime = taskByCode.get(item.code);
        if (!runtime) return item;
        const assignment = (runtime.assignment as TaskAssignment | null | undefined) ?? null;
        return {
          ...item,
          assignee: assignment
            ? assignment.assignee_display_name || assignment.assignee_bot_id
            : null,
        };
      }),
    [mainGraph.items, taskByCode],
  );

  const selectedRuntime = selectedItem?.kind === "task" ? taskByCode.get(selectedItem.code) : undefined;
  const selectedMappedTask = useMemo(
    () => mappedTasks.find((task) => task.code === selectedItem?.code),
    [mappedTasks, selectedItem],
  );
  // Before PLAN confirmation the task list is empty, but the plan card is already
  // on the graph item. Keep the same detail heading the architecture chip opens.
  const selectedPlanTask = useMemo(() => {
    if (selectedMappedTask || selectedItem?.kind !== "task") return null;
    const detail = (selectedItem.detail ?? {}) as { state?: unknown; card?: RunTask["card"] };
    if (!detail.card || typeof detail.card !== "object") return null;
    const [mapped] = mapTasks([
      {
        code: selectedItem.code,
        state: typeof detail.state === "string" ? detail.state : "pending",
        card: detail.card,
      },
    ]);
    return mapped ?? null;
  }, [selectedMappedTask, selectedItem]);
  const detailTask = selectedMappedTask ?? selectedPlanTask;

  const selectedWaitReason = useMemo(
    () => taskWaitReason(selectedRuntime, selectedItem || { dependsOn: [] }, taskByCode),
    [selectedRuntime, selectedItem, taskByCode],
  );

  const isTaskSelected = selectedItem?.kind === "task" && selectedItem.detail?.revision !== undefined;
  // The dispatch surface has one gate, shared by the dock shell, the details
  // shell and the control itself: an explicitly selected task node only.
  // (selectedItem may fall back to the first child after a package click.)
  const assignmentSurfaceOpen = Boolean(
    isTaskSelected && selectedRuntime && selectedId && selectedItem?.id === selectedId,
  );
  const tabs = WORKSTATION_TABS.map((key) => ({ key, label: WORKSTATION_TAB_LABELS[key] }));

  const renderControls = (compact: boolean) => (
    <div className={`task-controls${compact ? " is-compact" : ""}`}>
      <label className="task-control-reason">
        <span>操作理由 <small>跳过、强制通过时必填</small></span>
        <Input
          size="small"
          aria-label="任务控制理由"
          placeholder="填写本次操作的原因"
          value={controlReason}
          onChange={(e) => setControlReason(e.target.value)}
        />
      </label>
      <div className="task-action-groups">
        {TASK_ACTION_GROUPS.map((group) => (
          <div className="task-action-group" role="group" aria-label={group.label} key={group.label}>
            <span className="task-action-group-label">{group.label}</span>
            <div className="task-action-buttons">
              {group.actions.map((action) => (
                <Button
                  key={action}
                  size="small"
                  type="default"
                  disabled={legacyRetired || !controlEnabled(action, selectedItem!.detail.state)}
                  loading={controlMut.isPending && controlMut.variables?.action === action}
                  onClick={() =>
                    controlMut.mutate({
                      code: selectedItem!.code,
                      action,
                      revision: selectedItem!.detail.revision,
                    })
                  }
                >
                  {TASK_ACTION_LABELS[action]}
                </Button>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );

  // A2 dispatch: only real task nodes with a runtime revision can be assigned.
  // The write updates the badge immediately, then the 2s task poll replaces it.
  const renderAssignment = (compact: boolean) => {
    if (!assignmentSurfaceOpen) return null;
    return (
      <TaskAssignmentControl
        runId={activeRunId}
        taskCode={selectedItem!.code}
        taskRevision={selectedRuntime.revision}
        assignment={(selectedRuntime.assignment as TaskAssignment | null) ?? null}
        members={teamMembers}
        actorBotId={actorBotId}
        actorIsLeader={actorIsLeader}
        runStatus={run?.status}
        staticReadOnly={staticReadOnly}
        readOnly={legacyRetired}
        compact={compact}
        showNote
        showPermissionHint
        onAssigned={(assignment, revision) =>
          setAssignmentOverrides((current) => ({
            ...current,
            [selectedItem!.code]: { assignment, revision },
          }))
        }
        onRefresh={refreshAll}
      />
    );
  };

  return (
    <div className="ws">
      <div className={layout.bodyClassName} style={layout.bodyStyle} ref={layout.bodyRef}>
        <aside
          className="ws-left"
          id={LEFT_PANEL_ID}
          aria-label="工作台运行面板"
          ref={layout.leftRef}
          tabIndex={-1}
        >
          {activeRunId && (
            <section className="ws-summary" aria-label="运行摘要" data-testid="run-summary">
              <div className="ws-summary-head">
                <strong className="ws-summary-name" title={summaryTitle}>
                  {summaryTitle}
                </strong>
                {/* v6：「完整流程」badge 的位置换成「回到项目讨论」；设计规格/已下线徽章保留。 */}
                {!(modeBadge === "完整流程" && projectId && !staticReadOnly) && (
                  <span className="mode-badge" data-testid="mode-badge">{modeBadge}</span>
                )}
                {projectId && !staticReadOnly && (
                  <Link className="ws-back-to-project" data-testid="back-to-project" to={`/projects/${projectId}`}>
                    回到项目讨论
                  </Link>
                )}
                <Tooltip title="刷新">
                  <Button size="small" type="text" aria-label="刷新" icon={<ReloadOutlined />} onClick={refreshAll} />
                </Tooltip>
              </div>
              <div className={`ws-status-line tone-${statusLine.tone}`} role="status" data-testid="run-status-line">
                <span
                  className={`dot ${statusLine.tone === "done" ? "completed" : statusLine.tone === "awaiting" ? "awaiting" : statusLine.tone === "error" ? "error" : statusLine.tone === "progress" ? "in_progress" : "pending"}`}
                  aria-hidden="true"
                />
                {statusLine.text}
              </div>
              {run && (
                <div className="ws-run-actions" data-testid="run-actions">
                  <Tooltip title="自动批准当前挂起关卡以快速推进">
                    <span className="pill auto-advance">
                      <Switch size="small" aria-label="自动过关" checked={autoAdvanceActive} disabled={legacyRetired || Boolean(run?.automation)} onChange={setAutoAdvance} />
                      自动过关
                    </span>
                  </Tooltip>
                  {run.stage === "7" && (
                    <Button
                      size="small"
                      type="primary"
                      aria-label="调度执行"
                      icon={<PlayCircleOutlined />}
                      loading={scheduleMut.isPending}
                      disabled={!canSchedule}
                      onClick={() => scheduleMut.mutate()}
                    >
                      调度执行
                    </Button>
                  )}
                  {run.stage === "8" && run.status !== "done" && !pendingGate && (
                    <Button
                      size="small"
                      type="primary"
                      icon={<CheckOutlined />}
                      loading={acceptMut.isPending}
                      disabled={legacyRetired || runQueryFailed || importingDesign}
                      onClick={() => acceptMut.mutate()}
                    >
                      生成验收报告
                    </Button>
                  )}
                  {runPauseKind && (
                    <Button
                      size="small"
                      icon={runPauseKind === "resume" ? <CaretRightOutlined /> : <PauseOutlined />}
                      aria-label={runPauseKind === "resume" ? "恢复" : "暂停"}
                      data-testid="run-pause-resume"
                      disabled={!runPauseEnabled || runCtrlMut.isPending}
                      loading={runCtrlMut.isPending}
                      onClick={() => runCtrlMut.mutate(runPauseKind)}
                    >
                      {runPauseKind === "resume" ? "恢复" : "暂停"}
                    </Button>
                  )}
                </div>
              )}
              {run?.idea && (
                <div className="ws-idea-bubble" data-testid="run-idea">
                  <p>{run.idea}</p>
                </div>
              )}
            </section>
          )}
          {showComposer && (
          <section className="composer glass-panel" aria-labelledby="composer-heading">
            <div className="panel-heading">
              <span className="panel-icon"><ThunderboltOutlined /></span>
              <h2 id="composer-heading">
                {legacyRetired
                  ? "历史运行（只读）"
                  : waitingForRun && composerMode === "idea"
                    ? "运行加载中"
                    : composerMode === "design"
                      ? "设计规格输入"
                      : "想法输入"}
              </h2>
            </div>
            {legacyRetired ? (
              <Alert
                type="warning"
                showIcon
                data-testid="retired-run-notice"
                message="已下线，只读，不支持继续调用"
                description="该历史运行由已下线的 DeepSeek 专用入口创建。历史产物、事件与任务快照仍可查看；新建、重试、恢复或继续生成 PLAN 均不会发往模型。"
              />
            ) : (
              <>
            <Segmented
                block
                size="small"
                aria-label="选择流程入口"
                value={composerMode}
                disabled={waitingForRun}
                onChange={(val) => setFlowMode(val as "idea" | "design")}
                options={[
                  { label: "完整流程", value: "idea" },
                  { label: "从设计规格开始", value: "design" },
                ]}
              />
            {waitingForRun && composerMode === "idea" ? (
              <div className="mono muted">正在加载运行…</div>
            ) : composerMode === "design" ? (
              <DesignSpecInput
                projectName={projectName}
                onProjectName={setProjectName}
                onCreated={handleDesignCreated}
                watchingImport={importingDesign}
                importArtifacts={artifacts}
                projectId={designProjectId}
                onProjectId={setSessionProjectId}
                runId={activeRunId}
                editSourceSignal={editSourceSignal}
              />
            ) : (
              <>
                <div className="composer-fields">
                  <input
                    className="composer-name"
                    aria-label="项目名称"
                    value={projectName}
                    onChange={(e) => setProjectName(e.target.value)}
                    placeholder="项目名称"
                  />
                  <ProjectStorageField value={storageDirectory} onChange={setStorageDirectory} disabled={startRunMut.isPending} />
                  <textarea
                    aria-label="产品想法"
                    rows={3}
                    value={ideaInput}
                    onChange={(e) => setIdeaInput(e.target.value)}
                    placeholder="用一两句话描述产品想法…"
                  />
                </div>
                <div className="composer-actions">
                  <Tooltip title="创建后逐个关卡推进到任务分解并开始执行">
                    <Button
                      size="small"
                      type="text"
                      icon={<ThunderboltOutlined />}
                      loading={startRunMut.isPending}
                      onClick={() => startRunMut.mutate({ autoToExec: true })}
                    >
                      生成待审批计划
                    </Button>
                  </Tooltip>
                  <Button
                    size="small"
                    type="primary"
                    loading={startRunMut.isPending}
                    onClick={() => startRunMut.mutate({ autoToExec: false })}
                  >
                    启动 <ArrowRightOutlined />
                  </Button>
                </div>
              </>
            )}
              </>
            )}
          </section>
          )}

          {runQueryFailed && (
            <Alert
              type="warning"
              showIcon
              data-testid="run-status-error"
              message="状态查询失败"
              description={
                (runQueryError as Error)?.message
                  ? `未能读取运行状态：${(runQueryError as Error).message}。未开放暂停、批准或调度。`
                  : "未能读取运行状态，未开放暂停、批准或调度。"
              }
            />
          )}

          {showDesignPreview && (
            <DesignSpecPreview
              artifacts={artifacts}
              result={designView}
              hideProvenance
              onEditSource={() => setEditSourceSignal((n) => n + 1)}
            />
          )}

          {!runQueryFailed && !legacyRetired && <RevisionInbox rows={inboxRows} busy={reworkBusy}
            onOpen={id => void openRevisionDialog(id)} />}
          {pendingGate && !runQueryFailed && !legacyRetired && (
            <section className="gate-card glass-panel" aria-labelledby="gate-heading">
              <div>
                <div className="gate-kicker">等待你确认</div>
                <h2 className="gate-head" id="gate-heading">
                  <span className="dot awaiting" />
                  {pendingGate.kind}
                  {pendingGate.payload?.task && <small> · {pendingGate.payload.task}</small>}
                </h2>
              </div>
              {pendingGate.payload?.delivery_repair && <div style={{overflowWrap:"anywhere"}}>
                <strong>交付检查未通过 · 局部返工</strong>
                <p>{pendingGate.payload.delivery_repair.reason}</p>
                {pendingGate.payload.plan.tasks.filter((t: any) => pendingGate.payload.delivery_repair.codes.includes(t.code))
                  .map((t: any) => <div key={t.code}>
                    <strong>新增 {t.code} · {t.title}</strong>
                    <p>允许写入：{t.write_set.join("、")}</p>
                    <p>验收：{t.acceptance.map((a: any) => a.cmd.join(" ")).join("；")}</p>
                  </div>)}
                <p>保留原任务及消耗。批准后请确认恢复执行，由 Agent 补修并重新验收。</p>
              </div>}
              {pendingGate.kind === "文档检查失败" && Array.isArray(pendingGate.payload?.errors) && (
                <ul className="gate-errors" role="alert">
                  {pendingGate.payload.errors.map((error: string, index: number) => <li key={`${index}-${error}`}>{error}</li>)}
                </ul>
              )}
              {freezeConflict && (
                <div className="gate-freeze-conflict" data-testid="planning-freeze-conflict" role="alert">
                  <strong>规划冻结输入已变化</strong>
                  <p style={{ margin: "4px 0" }}>
                    变更项：{(freezeConflict.changed_sections || []).join("、") || "规划环境"}。请选择如何处理：
                  </p>
                  <div style={{ display: "grid", gap: 6 }}>
                    {(freezeConflict.choices || []).map((choice: any, index: number) => (
                      <div key={choice.action || index} style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <Button
                          size="small"
                          type={choice.action === "restore_environment" ? "primary" : "default"}
                          aria-label={choice.label || choice.action}
                          loading={resolveGateMut.isPending && resolveGateMut.variables?.freezeAction === choice.action}
                          disabled={gatesLocked}
                          onClick={() => resolveGateMut.mutate({ decision: "approve", freezeAction: choice.action })}
                        >
                          {choice.label || choice.action}
                        </Button>
                        {choice.description && <span className="muted" style={{ fontSize: 12 }}>{choice.description}</span>}
                      </div>
                    ))}
                  </div>
                </div>
              )}
              {pendingGate.kind === "想法补充" && (
                <Input.TextArea
                  rows={2}
                  aria-label="补充想法"
                  placeholder="补充缺失的用户或问题说明…"
                  value={supplementText}
                  onChange={(e) => setSupplementText(e.target.value)}
                />
              )}
              <Input
                size="small"
                aria-label="裁决理由"
                placeholder={
                  pendingGate.kind === "验收确认" && !pendingGate.payload?.pass
                    ? "验收未通过，人工批准必须填写理由"
                    : "裁决理由（可选）"
                }
                value={gateReason}
                onChange={(e) => setGateReason(e.target.value)}
              />
              <div className="gate-actions">
                {pendingGate.kind === "重排提案" || pendingGate.payload?.local_revision_required || (localRevisionCandidate?.mode === "task_revision" && !pendingGate.payload?.delivery_repair) ? <Button type="primary" size="small" onClick={() => void openRevisionDialog()}>查看局部修订</Button> : !freezeConflict && (pendingGate.kind !== "PLAN基线确认" || pendingGate.payload?.candidate_id || isPlanningV2Gate || isDesignRun) && <Button
                  type="primary"
                  size="small"
                  aria-label={pendingGate.kind === "文档检查失败" ? "确认重试" : isPlanningV2Gate || (isDesignRun && pendingGate.kind === "PLAN基线确认") ? "确认计划" : "批准并推进"}
                  loading={resolveGateMut.isPending && resolveGateMut.variables?.decision === "approve"}
                  disabled={
                    gatesLocked ||
                    (pendingGate.kind === "验收确认" && !pendingGate.payload?.pass && !gateReason.trim())
                  }
                  onClick={() => resolveGateMut.mutate({ decision: "approve" })}
                >
                  {pendingGate.kind === "文档检查失败" ? "确认重试" : isPlanningV2Gate || (isDesignRun && pendingGate.kind === "PLAN基线确认") ? "确认计划" : "批准并推进"}
                </Button>}
                <Button
                  size="small"
                  danger
                  type="text"
                  aria-label={pendingGate.kind === "DESIGN基线确认" && isDesignRun ? "驳回（需改原文重提）" : "驳回重写"}
                  loading={resolveGateMut.isPending && resolveGateMut.variables?.decision === "reject"}
                  disabled={gatesLocked}
                  onClick={() => resolveGateMut.mutate({ decision: "reject" })}
                >
                  {pendingGate.kind === "DESIGN基线确认" && isDesignRun ? "驳回（需改原文重提）" : "驳回重写"}
                </Button>
              </div>
            </section>
          )}

          {!runQueryFailed && !legacyRetired && (artifacts?.planning_v2 || pendingGate?.payload?.planning_v2) && (
            <PlanningV2Panel
              planning={artifacts?.planning_v2}
              summary={pendingGate?.payload?.planning_v2}
            />
          )}

          {!legacyRetired && <ProjectAutomationPanel run={run} tasks={Array.isArray(tasks) ? tasks : []} onChange={refreshAll} confirmationRequest={executionConfirmation}
            onConfirmationHandled={handled => setExecutionConfirmation(current => current?.runId === handled.runId && current.nonce === handled.nonce ? undefined : current)} />}

          {pendingGate && legacyRetired && (
            <div className="notice" data-testid="retired-gate-notice">
              <span>历史关卡「{pendingGate.kind}」保留为只读；已下线模式不支持继续裁决。</span>
            </div>
          )}

          {hasReadyTasks && !pendingGate && !legacyRetired && !run?.automation && (
            <div className="notice" data-testid="schedule-notice">
              <span>{scheduleNoticeText(scheduleMode)}</span>
              <Button
                size="small"
                type="primary"
                loading={scheduleMut.isPending}
                disabled={!canSchedule}
                onClick={() => scheduleMut.mutate()}
              >
                立即调度
              </Button>
            </div>
          )}

          <section className="progress-section" aria-labelledby="progress-heading">
            <div className="progress-summary glass-panel">
            <div className="section-title">
              <h2 id="progress-heading">进度</h2>
              <span className="hint mono">
                {completedCount}/{progressItems.length} · {overallPercent}%
              </span>
            </div>
            <div className="meter brand" role="progressbar" aria-label="整体进度" aria-valuenow={overallPercent} aria-valuemin={0} aria-valuemax={100}>
              <span style={{ width: `${overallPercent}%` }} />
            </div>
            </div>

            <details className="node-list">
            <summary>
              节点列表 <span className="hint mono">{allItems.length} 项 · 点选后在右侧查看详情</span>
            </summary>
            <div className="phase-list">
            {collapseEarlyPhases && (
              <details
                className="node-list-early"
                data-testid="node-list-early-phases"
                open={earlyGroupSelected || undefined}
              >
                <summary>
                  讨论与规格已完成
                  <span className="hint mono">{earlyPhases.reduce((n, p) => n + p.items.length, 0)} 项</span>
                </summary>
                {earlyPhases.map(renderPhase)}
              </details>
            )}
            {(collapseEarlyPhases ? laterPhases : phases).map(renderPhase)}
            </div>
            </details>
          </section>
        </aside>

        <WorkstationSplitter layout={layout} />

        <section className="canvas">
          <div className="canvas-toolbar">
            <WorkstationLayoutControls
              layout={layout}
              attention={pendingGate && !runQueryFailed ? `待确认：${pendingGate.kind}` : undefined}
            />
            <div className="chips" data-testid="workstation-tabs">
              {tabs.map((t) => (
                <button
                  key={t.key}
                  className={`chip ${activeTab === t.key ? "active" : ""}`}
                      aria-pressed={activeTab === t.key}
                  onClick={() => setActiveTab(t.key)}
                >
                  {t.label}
                </button>
              ))}
            </div>
          </div>

          <div className="canvas-body">
            {!activeRunId ? (
              availableRuns === undefined ? null : <div className="hero">
                <h1>
                  把一句想法，
                  <br />
                  推进成可交付的工程。
                </h1>
                <p>
                  在左侧写下产品想法并启动。多个角色会依次讨论、评审、产出规格与设计，再分解为任务交给编排器执行，每个关键节点都等你确认。
                </p>
                <div className="pipeline">
                  {PIPELINE.map((s, i) => (
                    <span key={s} style={{ display: "inline-flex", gap: 6 }}>
                      <span className="pill">{s}</span>
                      {i < PIPELINE.length - 1 && (
                        <span className="arrow">
                          <ArrowRightOutlined style={{ fontSize: 10 }} />
                        </span>
                      )}
                    </span>
                  ))}
                </div>
              </div>
            ) : (
              <>
                {activeTab === "graph" && (
                  <div className="graph-pane">
                    <ol className="stage-strip" aria-label="阶段概览" data-testid="stage-overview">
                      {stageDisplay.prefix.length > 0 && (
                        <li
                          className="stage-done-prefix"
                          data-testid="stage-overview-done-prefix"
                          title={stageDisplay.prefix.map((s) => `${s.label}：${STATUS_META[s.status].label}`).join("；")}
                        >
                          前段已完成
                        </li>
                      )}
                      {stageDisplay.steps.map((stage) => (
                        <li
                          key={stage.key}
                          className={`stage-step ${stage.current ? "current" : ""}`}
                          data-status={stage.status}
                          aria-current={stage.current ? "step" : undefined}
                          title={`${stage.label}：${STATUS_META[stage.status].label}${stage.rawState ? `（${stage.rawState}）` : ""}`}
                        >
                          <span className={`dot ${stage.status}`} aria-hidden="true" />
                          <span className="stage-label">{stage.label}</span>
                          <span className="stage-state">{stageStateLabel(stage, errorTaskCount)}</span>
                        </li>
                      ))}
                      <li className="stage-caption" data-testid="graph-caption">
                        {openedPackage && (
                          <button
                            type="button"
                            className="graph-back"
                            onClick={() => {
                              setOpenedPackage(null);
                              setSelectedId(null);
                            }}
                          >
                            ← 全部工作包
                          </button>
                        )}
                        <span>{graphCaption}</span>
                      </li>
                    </ol>
                    <TaskDependencyGraph
                      tasks={graphItems}
                      edges={mainGraph.edges}
                      feedbackEdges={showFeedback ? reworkFeedbackEdges : []}
                      highlightCodes={reworkHighlight}
                      onSelectProblem={(problemId) => {
                        selectProblem(problemId);
                        setActiveTab("exec");
                      }}
                      kind={mainGraph.kind}
                      selected={selectedItem?.id}
                      focusNodeId={selectedId}
                      onSelect={(nodeId) => {
                        const item = mainGraph.items.find((entry) => entry.id === nodeId);
                        if (item?.kind === "package") {
                          setOpenedPackage(nodeId);
                          setSelectedId(null);
                        } else {
                          setSelectedId(nodeId);
                        }
                      }}
                      emptyText={null}
                      fitKey={activeRunId || ""}
                      className="graph-flow"
                      overlay={
                        mainGraph.kind === "empty" ? (
                          <div className={`graph-empty tone-${emptyNotice.tone}`} role="status" data-testid="graph-empty">
                            <strong>{emptyNotice.title}</strong>
                            <span>{emptyNotice.detail}</span>
                          </div>
                        ) : null
                      }
                    />
                    {selectedItem && (
                      <div className="dock">
                        <div className="dock-heading">
                          <div className="dock-info">
                            <span className={`dot ${selectedItem.status}`} />
                            <span className="mono muted">{selectedItem.code}</span>
                            <span className="title">{selectedItem.title}</span>
                            <span className={`dock-state is-${selectedItem.status}`} title={selectedItem.rawState}>
                              {TASK_STATE_LABELS[selectedItem.rawState ?? ""] || selectedItem.rawState}
                            </span>
                          </div>
                          <Button size="small" onClick={() => setActiveTab(isTaskSelected ? "task" : "spec")}>
                            {isTaskSelected ? "详情" : "查看规格"}
                          </Button>
                        </div>
                        {isTaskSelected && <div className="dock-actions">{renderControls(true)}</div>}
                        {assignmentSurfaceOpen && (
                          <div className="dock-assignment" data-testid="dock-assignment">
                            {renderAssignment(true)}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

                {activeTab === "spec" && (
                  <div className="canvas-scroll" data-testid="spec-tab">
                    <div className="stack" style={{ maxWidth: 900 }}>
                      <section className="surface" data-testid="spec-approved" id="spec-panel" style={{ padding: 16 }}>
                        <ApprovedSpecPanel sessions={sessions} runId={activeRunId} />
                      </section>
                      <section className="surface" data-testid="spec-design" id="design-spec" style={{ padding: 16 }}>
                        <div className="section-title">
                          <h2 className="spec-design-title">设计规格</h2>
                        </div>
                        {artifactsPending && <p role="status">正在读取设计规格…</p>}
                        {artifactsFailed && <p role="alert">设计规格读取失败，请刷新工作台后重试。</p>}
                        {!artifactsPending && !artifactsFailed && !hasDesignContent(artifacts) && (
                          <p role="status">设计规格尚未生成或未写入快照。</p>
                        )}
                        {hasDesignContent(artifacts) && (
                          <DesignSpecDocument
                            design={artifacts?.design}
                            reviews={Array.isArray(artifacts?.design_reviews) ? artifacts.design_reviews : []}
                          />
                        )}
                      </section>
                    </div>
                  </div>
                )}

                {activeTab === "task" && (
                  <div className="canvas-scroll" data-testid="task-tab">
                    <div className="stack" style={{ maxWidth: 900 }}>
                      <TaskPlanPreview
                        plan={artifacts?.plan}
                        tasks={tasks || []}
                        provenance={run?.provenance}
                        onSelect={(code) => setSelectedId(code)}
                      />
                      {detailTask ? (
                        <section className="surface" data-testid="task-constraints" style={{ padding: 16 }}>
                          <div className="section-title" style={{ gap: 10, flexWrap: "wrap" }}>
                            <span data-testid="detail-task-code" className="mono">{detailTask.code}</span>
                            <span className="hint">{detailTask.status}</span>
                            <TaskPicker
                              label="切换任务"
                              tasks={mappedTasks.length ? mappedTasks : [detailTask]}
                              value={detailTask.code}
                              onPick={(code) => setSelectedId(code)}
                            />
                          </div>
                          {/* Persisted task input: role / deps / write set / acceptance / SPEC / context / memory. */}
                          <InputConstraintsPanel
                            task={detailTask}
                            runId={activeRunId}
                            actorBotId={actorBotId}
                            grantStatus={grantStatus}
                            grantErrorCategory={grantErrorCategory}
                            onShowFullSpec={() => setActiveTab("spec")}
                          />
                          {/* Fields the constraints panel does not carry stay honest here. */}
                          {selectedRuntime && (
                            <div className="kv task-result-summary">
                              <div className="k">等待原因</div>
                              <div data-testid="wait-reason">{selectedWaitReason || "不适用（已开始或已完成）"}</div>
                              {selectedRuntime.last_error && (
                                <>
                                  <div className="k">最近错误</div>
                                  <div className="task-result-error">{selectedRuntime.last_error}</div>
                                </>
                              )}
                              {selectedRuntime.prev_output && (
                                <>
                                  <div className="k">上一版产物</div>
                                  <details className="task-output-details"><summary>查看上一版产物</summary><pre>{selectedRuntime.prev_output}</pre></details>
                                </>
                              )}
                            </div>
                          )}
                          {assignmentSurfaceOpen && (
                            <div data-testid="detail-assignment" style={{ marginTop: 14 }}>
                              <div className="section-title">
                                <span>派发对象</span>
                                <span className="hint">课上标注 · 不改变执行角色</span>
                              </div>
                              {renderAssignment(false)}
                            </div>
                          )}
                          {isTaskSelected && selectedRuntime && (
                            <div style={{ marginTop: 14 }}>
                              <div className="section-title">任务控制</div>
                              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>{renderControls(false)}</div>
                              {selectedItem?.detail?.takeover_workspace && (
                                <div className="pill" style={{ marginTop: 10 }}>
                                  接管工作树 <span className="mono">{selectedItem.detail.takeover_workspace}</span>
                                </div>
                              )}
                            </div>
                          )}
                          {/* In-memory only: never persisted, never enters task context. */}
                          <div
                            data-testid="task-note-secondary"
                            data-secondary="true"
                            style={{ marginTop: 20, paddingTop: 12, borderTop: "1px solid rgba(82,115,140,.18)" }}
                          >
                            <label style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                              <span className="muted">任务备注（仅本页内存，未持久化、不进入任务上下文）</span>
                              <textarea
                                aria-label="任务备注"
                                rows={2}
                                value={taskNote}
                                onChange={(event) => setTaskNote(event.target.value)}
                              />
                            </label>
                          </div>
                        </section>
                      ) : (
                        <div className="well muted" style={{ padding: "14px 16px" }} data-testid="task-empty">
                          还没有任务；生成任务计划后，可在流程图或上方计划中选择一个任务。
                        </div>
                      )}
                    </div>
                  </div>
                )}

                {activeTab === "assign" && (
                  <div className="canvas-scroll" data-testid="assign-tab">
                    <div className="stack assignment-page-stack">
                      {/* A2/A3：复用项目页同一块派发板；写入仍是标注覆盖层。 */}
                      <TaskAssignmentBoard
                        runId={activeRunId}
                        tasks={mappedTasks}
                        members={teamMembers}
                        actorBotId={actorBotId}
                        actorIsLeader={actorIsLeader}
                        runStatus={run?.status || ""}
                        staticReadOnly={staticReadOnly}
                        usageTasks={assignmentUsage.data?.tasks}
                        usageLoading={assignmentUsage.isFetching}
                        usageError={assignmentUsage.isError ? "更新失败" : undefined}
                        onUsageRefresh={() => { void assignmentUsage.refetch(); }}
                        onRefresh={refreshAll}
                        onLocateTask={(code) => {
                          setSelectedId(code);
                          setActiveTab("task");
                        }}
                        onShowDiscussion={projectId && !staticReadOnly ? () => nav(`/projects/${projectId}`) : undefined}
                      />
                    </div>
                  </div>
                )}

                {activeTab === "exec" && (
                  <div className="canvas-scroll" data-testid="exec-tab">
                    <div className="stack" style={{ maxWidth: "100%" }}>
                      <TaskGanttChart
                        schedule={planSchedule}
                        tasks={tasks || []}
                        onSelect={(code) => {
                          setSelectedId(code);
                          setActiveTab("task");
                        }}
                      />
                      {/* 运行监控内含可编辑的任务/角色记忆（仅 Leader）；事件流由本页注入，不开第二条 EventSource。 */}
                      <RunMonitorPanel
                        runId={activeRunId!}
                        tasks={mappedTasks}
                        onLocateTask={(code) => {
                          setSelectedId(code);
                          setActiveTab("task");
                        }}
                        onRefresh={refreshAll}
                        actorBotId={actorBotId}
                        actorIsLeader={actorIsLeader}
                        events={events}
                        connection={eventConnection}
                        connectionError={eventConnectionError}
                        reconnect={reconnectEvents}
                        rework={{
                          active: reworkProblems.filter((item: any) => !["resolved", "rejected", "accepted_risk"].includes(item.workflow_state)).length,
                          counts: (reworkRes as any)?.counts || {},
                          projection_pending: Boolean((reworkRes as any)?.projection_pending),
                        }}
                      />
                      {projectId && actorBotId && (
                        <ProjectMemoryPanel projectId={projectId} actorBotId={actorBotId} isLeader={actorIsLeader} />
                      )}
                      <DiscussionReviewPanel ballots={ballots} dissentItems={dissentItems} bots={bots} />
                      <DefectList
                        defects={defects}
                        onLocateTask={(code) => {
                          setSelectedId(code);
                          setActiveTab("task");
                        }}
                      />
                      <div className="chip" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                        <Switch size="small" checked={showFeedback} onChange={setShowFeedback} />
                        反馈线
                      </div>
                      <ReworkListPanel
                        problems={reworkProblems}
                        selectedId={selectedProblemId}
                        projectionPending={Boolean((reworkRes as any)?.projection_pending)}
                        onSelect={(problemId) => {
                          selectProblem(problemId);
                          setReworkError(null);
                          setVerificationAuthorizationRequired(false);
                          setVerificationAuthorizationScope(null);
                        }}
                      />
                      <button type="button" className="chip" data-testid="inspect-run-recovery"
                        disabled={reworkBusy || legacyRetired}
                        onClick={() => void runReworkCommand(async () => {
                          const result = await api.inspectRework(activeRunId!, reworkActor);
                          if (result.plan_problem_id) selectProblem(result.plan_problem_id);
                          refreshAll();
                        })}
                      >整理失败原因与退回建议</button>
                      {reworkError && !selectedProblem && <p role="alert">{reworkError}</p>}
                      {selectedProblem && (
                        <>
                          <ReworkDetailPanel
                            problem={selectedProblem}
                            detail={reworkDetail || undefined}
                            verifying={reworkBusy}
                            authorizationRequired={verificationAuthorizationRequired}
                            authorizationScope={verificationAuthorizationScope}
                            hasAdoptedPlan={Boolean(Array.isArray((artifacts as any)?.workflow_adopted_candidates) && (artifacts as any).workflow_adopted_candidates.some((candidate: any) => candidate?.status === "adopted" && candidate?.rework_problem_id === selectedProblem.problem_id))}
                            error={reworkError}
                            planHash={run?.plan_hash || ""}
                            onApproveSingleTask={(body) => void runReworkCommand(async () => {
                              const result = await api.approveSingleTaskAuthorization(
                                selectedProblem.problem_id, body, reworkActor,
                              );
                              message.success("单任务执行授权已批准（尚未启动）；请核对后单独点击开始。");
                              await refetchReworkDetail();
                              refreshAll();
                            })}
                            onStartSingleTask={(authorizationId) => void runReworkCommand(async () => {
                              const result = await api.startSingleTaskExecution(
                                selectedProblem.problem_id,
                                { expected_revision: selectedProblem.revision, authorization_id: authorizationId },
                                reworkActor,
                                `single-task-${selectedProblem.problem_id}-${authorizationId}`,
                              );
                              if (result?.execution?.status === "succeeded") {
                                message.success("目标任务已完成一次授权编码尝试；不会自动派发其他任务。");
                              } else {
                                message.warning("单任务执行已结束但未成功；授权已使用，不会自动二次编码。");
                              }
                              refreshAll();
                            })}
                            onRevokeSingleTask={(authorizationId) => void runReworkCommand(async () => {
                              await api.revokeSingleTaskAuthorization(
                                selectedProblem.problem_id,
                                authorizationId,
                                { expected_revision: selectedProblem.revision, reason: "工作台撤销单任务授权" },
                                reworkActor,
                              );
                              message.info("单任务执行授权已撤销。");
                              refreshAll();
                            })}
                            onRefresh={() => void refreshRework()}
                            onRequestAuthorization={() => {
                              if (!activeRunId) return;
                              setExecutionConfirmation(previous => ({
                                runId: activeRunId, nonce: (previous?.nonce || 0) + 1, planHash: run?.plan_hash,
                              }));
                              message.info("请在“项目自动执行”面板重新确认当前计划与执行授权。");
                              document.querySelector('[data-testid="project-automation"]')?.scrollIntoView?.({ behavior: "smooth" });
                            }}
                            onVerify={() => void runReworkCommand(async () => {
                              setVerificationAuthorizationRequired(false);
                              setVerificationAuthorizationScope(null);
                              const result: any = await api.requestIndependentVerification(
                                selectedProblem.problem_id, { retry: false }, reworkActor,
                              );
                              if (result?.requires_authorization) {
                                setVerificationAuthorizationRequired(true);
                                setVerificationAuthorizationScope(result.authorization_scope || null);
                                message.warning("此运行尚未授权，请核对限定范围后确认复验授权。");
                              } else if (result?.detail?.problem?.workflow_state === "resolved") {
                                message.success("独立复验通过，已解除阻塞；后续任务将按依赖继续。");
                              } else if (result?.detail?.problem?.workflow_state === "reverifying") {
                                message.info("复验尚未覆盖全部检查点，请查看证据后重试或等待自动流程。");
                              } else {
                                message.warning("独立复验未通过，阻塞保持不变；请查看证据。");
                              }
                              refreshAll();
                            })}
                            onConfirmReverifyAuthorization={(scope) => void (async () => {
                              const ok = await runReworkCommand(async () => {
                                const result: any = await api.authorizeReverify(
                                  selectedProblem.problem_id,
                                  {
                                    confirm_reverify: true,
                                    expected_revision: scope.run_revision,
                                    plan_hash: scope.plan_hash,
                                    problem_id: scope.problem_id,
                                    task_codes: scope.task_codes,
                                    check_ids: scope.check_ids,
                                    budget_limit: scope.budget_limit,
                                    reason: "工作台确认限定范围复验授权",
                                  },
                                  reworkActor,
                                );
                                if (result?.requires_authorization) {
                                  setVerificationAuthorizationRequired(true);
                                  setVerificationAuthorizationScope(result.scope || scope);
                                  message.warning("授权未生效，请刷新后重新确认。");
                                  return;
                                }
                                setVerificationAuthorizationRequired(false);
                                setVerificationAuthorizationScope(null);
                                if (result?.detail?.problem?.workflow_state === "resolved") {
                                  message.success("限定范围复验通过，已解除阻塞；后续任务可按原授权继续。");
                                } else if (result?.detail?.problem?.workflow_state === "reverifying") {
                                  message.info("复验尚未覆盖全部检查点，请查看证据后重试。");
                                } else {
                                  message.warning("独立复验未通过，阻塞保持不变；请查看证据。");
                                }
                                refreshAll();
                              });
                              if (!ok) {
                                setVerificationAuthorizationScope(null);
                                message.warning("授权或复验失败，请刷新状态后重新确认限定范围。");
                              }
                            })()}
                            onRetryVerification={() => void runReworkCommand(async () => {
                              setVerificationAuthorizationRequired(false);
                              setVerificationAuthorizationScope(null);
                              const result: any = await api.requestIndependentVerification(
                                selectedProblem.problem_id, { retry: true }, reworkActor,
                              );
                              if (result?.requires_authorization) {
                                setVerificationAuthorizationRequired(true);
                                setVerificationAuthorizationScope(result.authorization_scope || null);
                                message.warning("执行授权缺失或过期，请先重新确认授权。");
                              } else if (result?.detail?.problem?.workflow_state === "resolved") {
                                message.success("重试复验通过，已解除阻塞。");
                              } else {
                                message.warning("重试复验仍未通过，请查看最新证据。");
                              }
                              refreshAll();
                            })}
                            onLocateTask={(code) => {
                              setSelectedId(code);
                              setActiveTab("task");
                            }}
                            onReconcile={(decision) =>
                              void runReworkCommand(async () => {
                                await api.reconcileRework(
                                  selectedProblem.problem_id,
                                  {
                                    decision,
                                    reason: decision === "mark_failed" ? "人工确认执行失败" : "人工确认执行成功",
                                    expected_revision: selectedProblem.revision,
                                  },
                                  reworkActor,
                                );
                              })
                            }
                          />
                          <ReworkImpactPanel
                            impact={(reworkPreview as any)?.impact || selectedProblem.route_plan?.impact}
                            route={selectedProblem.route_plan?.route}
                            onLocateTask={(code) => {
                              setSelectedId(code);
                              setActiveTab("task");
                            }}
                          />
                          {!revisionDialogOpen && <ReworkPlanPanel preview={reworkPreview} busy={reworkBusy}
                            onApprove={approvePlanRevision} onContinue={continueAfterRevision} run={run} tasks={Array.isArray(tasks) ? tasks : []} />}
                          {!revisionDialogOpen && <UpstreamRepairPanel key={selectedProblem.problem_id} preview={reworkPreview} {...upstreamProps} />}
                          {!revisionDialogOpen && !scopedReview(reworkPreview, run) && <ReworkDecisionPanel
                            problem={selectedProblem}
                            plan={(reworkPreview as any)?.plan || selectedProblem.route_plan}
                            revisionReason={agentRevisionReason(reworkPreview)}
                            generationRequest={reworkPreview?.generation_request}
                            actorKind="human"
                            busy={reworkBusy}
                            error={reworkError}
                            onRefresh={() => void refreshRework()}
                            onDecide={(action, reason, adjudications) =>
                              void runReworkCommand(async () => {
                                const result = await api.decideRework(
                                  selectedProblem.problem_id,
                                  {
                                    decision: action,
                                    reason,
                                    expected_revision: selectedProblem.revision,
                                    ...(adjudications?.length ? { finding_adjudications: adjudications } : {}),
                                  },
                                  reworkActor,
                                );
                                if (result.queued) message.info("请求已登记，当前批次结束后自动生成候选，无需重复提交。");
                                else if (action === "approve") message.success(result.plan?.route === "plan_rework"
                                  ? "候选已生成，请审查差异并批准新计划。" : "路线已批准，请确认后点击开始修复。");
                                refreshAll();
                              })
                            }
                            onExecute={() =>
                              void runReworkCommand(async () => {
                                await api.executeRework(
                                  selectedProblem.problem_id,
                                  {
                                    expected_revision: selectedProblem.revision,
                                    idempotency_key: `execute-${selectedProblem.problem_id}-${selectedProblem.revision}`,
                                  },
                                  reworkActor,
                                );
                              })
                            }
                          />}
                        </>
                      )}
                      <section className="surface" data-testid="exec-timeline" style={{ padding: 16 }}>
                        <div className="section-title">
                          <span>事件时间线</span>
                          <span className="hint mono">
                            {eventConnection === "error" ? "连接已断开" : eventConnection === "live" ? "实时" : "连接中"}
                          </span>
                        </div>
                        <RunEventTimeline
                          events={events}
                          connection={eventConnection}
                          connectionError={eventConnectionError}
                          reconnect={reconnectEvents}
                          taskFilter={eventTaskFilter}
                          onTaskFilterChange={setEventTaskFilter}
                        />
                      </section>
                      <RequirementTracePanel runId={activeRunId!} />
                      <AgentEvaluationPanel runId={activeRunId!} />
                    </div>
                  </div>
                )}

                {activeTab === "repository" && (
                  <div className="canvas-scroll" data-testid="repository-tab">
                    {staticReadOnly ? (
                      <p role="status">静态项目不包含本地仓库与上传记录。</p>
                    ) : projectId ? (
                      <ProjectRepositoryPanel key={projectId} projectId={projectId} standalone />
                    ) : runQueryFailed ? (
                      <p role="alert">运行读取失败，无法获取项目仓库。</p>
                    ) : runPending ? (
                      <p role="status">正在读取项目信息…</p>
                    ) : (
                      <p role="status">当前运行尚未关联项目，暂无仓库记录。</p>
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        </section>
      </div>
      <Modal title="局部修订审查" open={revisionDialogOpen} width={960} centered
        footer={<div className="rework-review-footer">
          {reworkError && <Alert type="error" showIcon message={`操作未完成：${reworkError}`} />}
          <div className="rework-review-footer-controls">
            <Button size="large" disabled={reworkBusy} onClick={() => setRevisionDialog(null)}>关闭</Button>
            {pendingGate?.payload?.local_revision_required && revisionDialogQuery.data?.candidate?.status === "adopted"
              ? <Button type="primary" onClick={() => void openRevisionDialog(inboxRows.find(r => r.state !== "approved")?.id)}>查看本轮修订</Button>
              : !revisionLookupError && !revisionDialogQuery.error && <ReworkPlanActions preview={revisionDialogQuery.data} busy={reworkBusy}
              onApprove={approvePlanRevision} onContinue={continueAfterRevision} run={run} tasks={Array.isArray(tasks) ? tasks : []} />}
          </div>
        </div>}
        onCancel={() => !reworkBusy && setRevisionDialog(null)} closable={!reworkBusy} maskClosable={!reworkBusy}
        styles={{ body: { maxHeight: "calc(100dvh - 260px)", overflowY: "auto" } }}>
        {revisionLookupError || revisionDialogQuery.error ? <Alert type="error" showIcon
          message={revisionLookupError || `修订差异读取失败：${revisionDialogQuery.error?.message || "请重试"}`}
          action={<Button onClick={() => revisionLookupError ? void openRevisionDialog() : void revisionDialogQuery.refetch()}>重试读取</Button>} />
          : !revisionDialog?.problemId || revisionDialogQuery.isPending ? <p role="status">正在加载局部修订差异…</p>
          : <>
            <ReworkPlanPanel preview={revisionDialogQuery.data} busy={reworkBusy} showActions={false} onApprove={approvePlanRevision} run={run} tasks={Array.isArray(tasks) ? tasks : []} />
            <UpstreamRepairPanel key={revisionDialog.problemId} preview={revisionDialogQuery.data} {...upstreamProps} />
            {showTaskRevisionEditor && revisionDialogQuery.data && <TaskRevisionEditor key={`${revisionDialog.problemId}-${revisionDialogQuery.data?.problem?.revision}`}
              preview={revisionDialogQuery.data} busy={reworkBusy} onSubmit={submitTaskRevision} />}
            {!scopedReview(revisionDialogQuery.data, run) && (!revisionDialogQuery.data?.plan_changes?.length || revisionDialogQuery.data?.plan?.route !== "plan_rework") && <Alert type="info" showIcon message={revisionDialogQuery.data?.plan?.route === "plan_rework"
              ? "尚无可审查的任务修订差异，请核对诊断说明并生成候选，再审查差异。"
              : "当前问题无需修改任务计划。请核对当前诊断与处理依据并批准路线；开始修复仍需单独确认。"} />}
            {!scopedReview(revisionDialogQuery.data, run) && (revisionDialogQuery.data?.plan?.route !== "plan_rework" || !revisionDialogQuery.data?.candidate) && revisionDialogQuery.data?.problem && <ReworkDecisionPanel
              problem={revisionDialogQuery.data.problem} plan={revisionDialogQuery.data.plan} busy={reworkBusy}
              revisionReason={agentRevisionReason(revisionDialogQuery.data)}
              generationRequest={revisionDialogQuery.data.generation_request}
              hideApprove={showTaskRevisionEditor}
              onDecide={(action, reason, adjudications) => void runReworkCommand(async () => {
                const problem = revisionDialogQuery.data!.problem;
                const result = await api.decideRework(problem.problem_id, {
                  decision: action, reason, expected_revision: problem.revision,
                  ...(adjudications?.length ? { finding_adjudications: adjudications } : {}),
                }, reworkActor);
                if (result.queued) message.info("请求已登记，当前批次结束后自动生成候选，无需重复提交。");
                else if (action === "approve") message.success(result.plan?.route === "plan_rework"
                  ? "候选已生成，请审查差异并批准新计划。" : "路线已批准，请确认后点击开始修复。");
                refreshAll();
              })}
              onExecute={() => void runReworkCommand(async () => {
                const problem = revisionDialogQuery.data!.problem;
                await api.executeRework(problem.problem_id, {
                  expected_revision: problem.revision,
                  idempotency_key: `execute-${problem.problem_id}-${problem.revision}`,
                }, reworkActor);
              })} />}
          </>}
      </Modal>
    </div>
  );
}
