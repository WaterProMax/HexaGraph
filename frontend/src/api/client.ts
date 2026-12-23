import {
  resolveStaticRead,
  staticRequestKind,
  withStaticProject,
  withStaticRun,
} from "../static/staticProject";

const BASE = "/api";

type PlanningOptions = { planning_version?: 2; planning_protocol?: "2.1" };

function planningFields(options: PlanningOptions) {
  if (options.planning_version === undefined && options.planning_protocol === undefined) return undefined;
  if (options.planning_version !== 2 || options.planning_protocol !== "2.1") {
    throw new Error("请选择完整的规划版本和协议");
  }
  return { planning_version: options.planning_version, planning_protocol: options.planning_protocol };
}

export class ApiError extends Error {
  status: number;
  category?: string;
  summary?: string;
  run_id?: string;

  constructor(
    message: string,
    init: { status: number; category?: string; summary?: string; run_id?: string },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = init.status;
    this.category = init.category;
    this.summary = init.summary;
    this.run_id = init.run_id;
  }
}

/** Empty 5xx bodies usually mean the dev proxy could not reach the backend. */
function emptyServerErrorMessage(status: number): string {
  return `后端没有响应（HTTP ${status}）。请确认后端已启动：make dev-backend（127.0.0.1:8765）`;
}

function parseApiError(status: number, text: string): ApiError {
  let category: string | undefined;
  let summary: string | undefined;
  let runId: string | undefined;
  let message = text.trim() || (status >= 500 ? emptyServerErrorMessage(status) : String(status));
  try {
    const body = JSON.parse(text) as { detail?: unknown; error_category?: unknown };
    // P2–P5 domain errors: {"error_category": "...", "detail": "..."}.
    if (typeof body?.error_category === "string" && body.error_category) {
      category = body.error_category;
    }
    const detail = body?.detail ?? body;
    if (detail && typeof detail === "object") {
      const rec = detail as Record<string, unknown>;
      // Legacy shape: {"detail": {category, summary, run_id}}.
      category = typeof rec.category === "string" ? rec.category : category;
      summary = typeof rec.summary === "string" ? rec.summary : undefined;
      runId = typeof rec.run_id === "string" ? rec.run_id : undefined;
      if (summary) message = summary;
      else if (typeof rec.message === "string" && rec.message) message = rec.message;
    } else if (typeof detail === "string" && detail) {
      message = detail;
    }
  } catch {
    // keep raw text; never invent secrets from the payload
  }
  return new ApiError(message, { status, category, summary, run_id: runId });
}

async function req(path: string, init?: RequestInit) {
  // 静态演示项目：读请求走本地快照，写请求一律拒绝，绝不触碰真实后端。
  const staticKind = staticRequestKind(path, init);
  if (staticKind === "write") {
    throw new ApiError("静态演示项目为只读快照，不支持修改。", {
      status: 409,
      category: "static_read_only",
    });
  }
  if (staticKind === "read") return resolveStaticRead(path);
  const res = await fetch(BASE + path, {
    ...init,
    // Spread init first so an actor-only header map cannot drop Content-Type.
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (!res.ok) {
    throw parseApiError(res.status, await res.text());
  }
  if (res.status === 204) return null;
  const text = await res.text();
  return text ? JSON.parse(text) : null;
}

/** Attach the explicit actor header required by discussion/acceptance routes. */
function botHeader(botId: string): Record<string, string> {
  return { "X-Bot-Id": botId };
}

export const api = {
  health: () => req("/health"),
  projects: async (includeArchived = false) =>
    withStaticProject(await req(`/projects${includeArchived ? "?include_archived=true" : ""}`)),
  createProject: (name: string, abbreviation = "", storageDirectory = "") =>
    req("/projects", { method: "POST", body: JSON.stringify({
      name, ...(abbreviation ? { abbreviation } : {}),
      ...(storageDirectory ? { storage_directory: storageDirectory } : {}),
    }) }),
  projectStorage: (path = "", signal?: AbortSignal): Promise<import("./types").ProjectStorage> =>
    req(`/project-storage${path ? `?path=${encodeURIComponent(path)}` : ""}`, { signal }),
  projectRepository: (projectId: string): Promise<import("./types").ProjectRepository> =>
    req(`/projects/${encodeURIComponent(projectId)}/repository`),
  projectLocalRun: (id: string, signal?: AbortSignal): Promise<import("./types").LocalRunStatus> =>
    req(`/projects/${encodeURIComponent(id)}/local-run`, { signal }),
  startProjectLocal: (id: string, body: import("./types").LocalRunConfirmation, prepare = false): Promise<import("./types").LocalRunStatus> =>
    req(`/projects/${encodeURIComponent(id)}/local-run/${prepare ? "prepare" : "start"}`, { method: "POST", body: JSON.stringify(body) }),
  stopProjectLocal: (id: string): Promise<import("./types").LocalRunStatus> =>
    req(`/projects/${encodeURIComponent(id)}/local-run/stop`, { method: "POST", body: "{}" }),
  saveProjectRunConfig: (id: string, config: import("./types").LocalRunConfig): Promise<import("./types").LocalRunStatus> =>
    req(`/projects/${encodeURIComponent(id)}/local-run/config`, { method: "PUT", body: JSON.stringify(config) }),
  openWechat: (id: string): Promise<{message: string}> =>
    req(`/projects/${encodeURIComponent(id)}/local-run/wechat`, { method: "POST", body: JSON.stringify({confirm_open:true}) }),
  reviewProject: (id: string): Promise<import("./types").ProjectReview> =>
    req(`/projects/${encodeURIComponent(id)}/repository/review`, { method: "POST", body: "{}" }),
  syncProjectRepository: (projectId: string, revision?: string) =>
    req(`/projects/${encodeURIComponent(projectId)}/repository/sync`, { method: "POST", body: JSON.stringify(revision ? {revision, confirm_commit:true} : {}) }),
  prepareProjectEnvironment: (projectId: string, body: import("./types").LocalRunConfirmation) =>
    req(`/projects/${encodeURIComponent(projectId)}/environment/prepare`, { method: "POST", body: JSON.stringify(body) }),
  archiveProject: (projectId: string) =>
    req(`/projects/${encodeURIComponent(projectId)}/archive`, { method: "POST", body: JSON.stringify({}) }),
  restoreProject: (projectId: string) =>
    req(`/projects/${encodeURIComponent(projectId)}/restore`, { method: "POST", body: JSON.stringify({}) }),
  createRun: (projectId: string, idea: string) =>
    req(`/projects/${projectId}/runs`, { method: "POST", body: JSON.stringify({ idea }) }),
  createDesignRun: (
    projectId: string,
    text: string,
    source: { kind: "text" | "file"; name?: string; note?: string },
    title = "",
    init?: RequestInit,
  ) =>
    req(`/projects/${projectId}/design-runs`, {
      method: "POST",
      body: JSON.stringify({ text, source, title }),
      signal: init?.signal,
    }),
  runs: async () => withStaticRun(await req("/runs")),
  run: (id: string, init?: RequestInit) => req(`/runs/${id}`, init),
  stages: (id: string) => req(`/runs/${id}/stages`),
  discussion: (id: string) => req(`/runs/${id}/discussion`),
  artifacts: (id: string, init?: RequestInit) => req(`/runs/${id}/artifacts`, init),
  /** Read-only CPM of the current plan (points). Empty plan → empty 200. */
  planSchedule: (id: string): Promise<import("./types").PlanSchedule> => req(`/runs/${id}/plan-schedule`),
  todos: (id: string) => req(`/runs/${id}/todos`),
  tasks: (id: string) => req(`/runs/${id}/tasks`),
  monitor: (id: string): Promise<import("./types").MonitorSnapshot> => req(`/runs/${id}/monitor`),
  task: (taskId: string) => req(`/tasks/${taskId}`),
  /** Step-level observation for one task's attempts (read-only). */
  executionTrace: (
    runId: string,
    taskCode: string,
  ): Promise<import("./types").ExecutionTrace> =>
    req(
      `/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskCode)}/execution-trace`,
    ),
  taskRoleMemory: (
    runId: string,
    taskCode: string,
    role: import("./types").TaskRole,
    botId: string,
  ): Promise<import("./types").TaskRoleMemory> =>
    req(`/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskCode)}/role-memory/${role}`, {
      headers: botHeader(botId),
    }),
  saveTaskRoleMemory: (
    runId: string,
    taskCode: string,
    role: import("./types").TaskRole,
    body: import("./types").TaskRoleMemoryUpdate,
    botId: string,
  ): Promise<import("./types").TaskRoleMemory> =>
    req(`/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskCode)}/role-memory/${role}`, {
      method: "PUT",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  deleteTaskRoleMemory: (
    runId: string,
    taskCode: string,
    role: import("./types").TaskRole,
    expectedRevision: number,
    botId: string,
  ): Promise<import("./types").TaskRoleMemory> =>
    req(
      `/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskCode)}/role-memory/${role}?expected_revision=${expectedRevision}`,
      { method: "DELETE", headers: botHeader(botId) },
    ),
  /** A1 dispatch overlay: Leader-only single-task write; null assignee clears. */
  assignTask: (
    runId: string,
    taskCode: string,
    body: import("./types").TaskAssignmentUpdate,
    botId: string,
  ): Promise<import("./types").RunTask> =>
    req(`/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskCode)}/assignment`, {
      method: "PUT",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  budget: (id: string) => req(`/runs/${id}/budget`),
  approveBudget: (id: string, body: import("./types").BudgetApprovalRequest) =>
    req(`/runs/${id}/budget/approvals`, { method: "POST", headers: { "X-Actor": "owner" }, body: JSON.stringify(body) }),
  trace: (id: string) => req(`/runs/${id}/trace`),
  events: (id: string, after = 0) => req(`/runs/${id}/events/history?after=${after}`),
  resolveGate: (gateId: string, decision: string, payload: object, expected_revision?: number) =>
    req(`/gates/${gateId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ decision, payload, ...(expected_revision !== undefined ? { expected_revision } : {}) }),
    }),
  control: (taskId: string, action: string, expected_revision: number, reason: string, payload: object = {}) =>
    req(`/tasks/${taskId}/${action}`, { method: "POST", body: JSON.stringify({ expected_revision, reason, payload }) }),
  schedule: (id: string) => req(`/runs/${id}/schedule`, { method: "POST" }),
  productVerification: (runId: string, signal?: AbortSignal): Promise<import("./types").ProductVerificationView> =>
    req(`/runs/${encodeURIComponent(runId)}/product-verification`, { signal }),
  verifyProduct: (runId: string, body: import("./types").ProductVerificationStart): Promise<import("./types").ProductVerificationView> =>
    req(`/runs/${encodeURIComponent(runId)}/product-verification`, { method: "POST", body: JSON.stringify(body) }),
  startAutomation: (id: string, body: {
    gate_id: string; plan_hash: string; expected_revision: number; confirm_local_execution: boolean;
    resume_failed_tasks?: boolean; additional_task_tokens?: Record<string, number>;
    reconcile_obsolete_attempts?: boolean;
  }) => req(`/runs/${id}/automation/start`, { method: "POST", body: JSON.stringify(body) }),
  stopAutomation: (id: string) => req(`/runs/${id}/automation/stop`, { method: "POST" }),
  accept: (id: string) => req(`/runs/${id}/accept`, { method: "POST" }),
  pauseRun: (id: string) => req(`/runs/${id}/pause`, { method: "POST" }),
  resumeRun: (id: string) => req(`/runs/${id}/resume`, { method: "POST" }),
  terminate: (id: string) => req(`/runs/${id}/terminate`, { method: "POST", body: JSON.stringify({ confirm: true }) }),
  models: () => req("/config/models"),
  llmModels: (providerRef = "dashscope", botId?: string) =>
    req(
      `/llm/models?provider_ref=${encodeURIComponent(providerRef)}${
        botId ? `&bot_id=${encodeURIComponent(botId)}` : ""
      }`,
    ) as Promise<{ provider_ref: string; items: string[]; source: string }>,

  // --- P2–P5 domains ---------------------------------------------------------
  bots: (status?: "active" | "archived") =>
    req(`/bots${status ? `?status=${status}` : ""}`),
  bot: (botId: string) => req(`/bots/${encodeURIComponent(botId)}`),
  createBot: (body: import("./types").BotCreate) =>
    req("/bots", { method: "POST", body: JSON.stringify(body) }),
  patchBot: (botId: string, body: import("./types").BotPatch) =>
    req(`/bots/${encodeURIComponent(botId)}`, { method: "PATCH", body: JSON.stringify(body) }),
  chatBot: (botId: string, messages: import("./types").ChatMessage[]): Promise<import("./types").ChatReply> =>
    req(`/bots/${encodeURIComponent(botId)}/chat`, { method: "POST", body: JSON.stringify({ messages }) }),
  botFiles: (botId: string): Promise<import("./types").BotFileLibrary> =>
    req(`/bots/${encodeURIComponent(botId)}/files`),
  uploadBotFile: (
    botId: string,
    body: { filename: string; content: string },
  ): Promise<import("./types").BotFileLibrary & { file: import("./types").BotFile }> =>
    req(`/bots/${encodeURIComponent(botId)}/files`, { method: "POST", body: JSON.stringify(body) }),
  deleteBotFile: (botId: string, fileId: string): Promise<null> =>
    req(`/bots/${encodeURIComponent(botId)}/files/${encodeURIComponent(fileId)}`, { method: "DELETE" }),
  archiveBot: (botId: string) =>
    req(`/bots/${encodeURIComponent(botId)}/archive`, { method: "POST", body: JSON.stringify({}) }),
  skills: () => req("/skills"),
  importSkill: (url: string) => req("/skills/import", { method: "POST", body: JSON.stringify({ url }) }),
  memberships: (projectId: string) => req(`/projects/${projectId}/memberships`),
  addMembership: (projectId: string, body: import("./types").MembershipCreate) =>
    req(`/projects/${projectId}/memberships`, { method: "POST", body: JSON.stringify(body) }),
  removeMembership: (projectId: string, botId: string) =>
    req(`/projects/${projectId}/memberships/${encodeURIComponent(botId)}`, { method: "DELETE" }),
  executionGrants: (runId: string) => req(`/runs/${runId}/execution-grants`),
  executionProfile: (runId: string) => req(`/runs/${runId}/execution-profile`),
  scheduleRun: (runId: string, taskCodes?: string[]) =>
    req(`/runs/${runId}/schedule`, {
      method: "POST",
      body: JSON.stringify(taskCodes ? { task_codes: taskCodes } : {}),
    }),

  // Discussion (C.5.6) requires X-Bot-Id as the actor.
  discussionSessions: (projectId: string, botId: string): Promise<{ items: import("./types").DiscussionSession[] }> =>
    req(`/projects/${projectId}/discussion-sessions`, { headers: botHeader(botId) }),
  discussionSession: (sessionId: string, botId: string): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}`, { headers: botHeader(botId) }),
  discussionProposals: (sessionId: string, botId: string): Promise<{ items: import("./types").DiscussionProposal[] }> =>
    req(`/discussion-sessions/${sessionId}/proposals?include_history=true`, { headers: botHeader(botId) }),
  discussionReviews: (sessionId: string, botId: string): Promise<{ items: import("./types").ReviewBallot[] }> =>
    req(`/discussion-sessions/${sessionId}/reviews`, { headers: botHeader(botId) }),
  resolveDiscussion: (
    sessionId: string,
    body: {
      decision: "approved" | "rejected" | "request_changes";
      comment?: string;
      run_id?: string;
      reopen_mode?: "resynthesize" | "revise_round";
    },
    botId: string,
  ): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}/resolve`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  createDiscussionSession: (
    projectId: string,
    body: import("./types").DiscussionSessionCreate,
    botId: string,
  ): Promise<import("./types").DiscussionSession> =>
    req(`/projects/${projectId}/discussion-sessions`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  clarifyDiscussionScope: (
    sessionId: string,
    body: { expected_version: number; text?: string },
    botId: string,
  ): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}/scope/clarify`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  adoptDiscussionScope: (
    sessionId: string,
    version: number,
    botId: string,
  ): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}/scope/adopt`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify({ version }),
    }),
  runDiscussion: (
    sessionId: string,
    botId: string,
  ): Promise<{ running: boolean; session: import("./types").DiscussionSession }> =>
    req(`/discussion-sessions/${sessionId}/run`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify({}),
    }),
  discussionMessages: (
    sessionId: string,
    after: number,
    botId: string,
  ): Promise<{ items: import("./types").DiscussionMessage[] }> =>
    req(`/discussion-sessions/${sessionId}/messages?after=${Math.max(0, Math.floor(after))}`, {
      headers: botHeader(botId),
    }),
  pauseDiscussion: (
    sessionId: string,
    botId: string,
    expectedRevision?: number,
  ): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}/pause`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(expectedRevision === undefined ? {} : { expected_revision: expectedRevision }),
    }),
  resumeDiscussion: (
    sessionId: string,
    body: { skip_bot_ids?: string[]; expected_revision?: number },
    botId: string,
  ): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}/resume`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify({
        ...(body.skip_bot_ids?.length ? { skip_bot_ids: body.skip_bot_ids } : {}),
        ...(body.expected_revision === undefined ? {} : { expected_revision: body.expected_revision }),
      }),
    }),
  terminateDiscussion: (sessionId: string, botId: string): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}/terminate`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify({ confirm: true }),
    }),
  addDiscussionIntervention: (
    sessionId: string,
    body: { expected_revision: number; text: string },
    botId: string,
  ): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}/interventions`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  endDiscussionRound: (
    sessionId: string,
    body: { expected_revision: number; reason: string; confirm: true },
    botId: string,
  ): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}/end-round`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  startDiscussionRound: (
    sessionId: string,
    body: { expected_revision: number; round?: number },
    botId: string,
  ): Promise<import("./types").DiscussionSession> =>
    req(`/discussion-sessions/${sessionId}/rounds/start`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  supplementDiscussion: (
    sessionId: string,
    text: string,
    botId: string,
    options: { resolveDissent?: boolean } = {},
  ): Promise<{
    session_id: string;
    steer: { id: string; action: "append" | "revise_remaining" | "rerun_round"; instruction: string };
  }> =>
    req(`/discussion-sessions/${sessionId}/supplement`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...botHeader(botId) },
      body: JSON.stringify({
        text,
        resolve_dissent: options.resolveDissent ?? false,
      }),
    }),
  designDiscussion: (
    sessionId: string,
    botId: string,
    options: PlanningOptions & { retry?: boolean } = {},
  ): Promise<{
    run_id: string;
    status: import("./types").DiscussionDesignProgress["status"];
    attempt: number;
    started: boolean;
  }> =>
    req(`/discussion-sessions/${sessionId}/design`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify({ retry: options.retry === true, ...planningFields(options) }),
    }),
  planDiscussion: (sessionId: string, botId: string, options: PlanningOptions = {}): Promise<{ run_id: string }> =>
    req(`/discussion-sessions/${sessionId}/plan`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(planningFields(options)),
    }),
  getRepositoryAnalysisAuthorization: (
    sessionId: string,
    botId: string,
  ): Promise<{
    policy: {
      question: string;
      included_scope: string[];
      excluded_scope: string[];
      scope_version: string;
    };
    authorization: Record<string, unknown>;
    project_has_repository?: boolean;
  }> =>
    req(`/discussion-sessions/${sessionId}/repository-analysis-authorization`, {
      headers: botHeader(botId),
    }),
  setRepositoryAnalysisAuthorization: (
    sessionId: string,
    botId: string,
    authorized: boolean,
    reason = "",
  ): Promise<{
    policy: {
      question: string;
      included_scope: string[];
      excluded_scope: string[];
      scope_version: string;
    };
    authorization: Record<string, any>;
  }> =>
    req(`/discussion-sessions/${sessionId}/repository-analysis-authorization`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...botHeader(botId) },
      body: JSON.stringify({ authorized, reason }),
    }),
  discussionEventsUrl: (sessionId: string, botId: string): string =>
    `/api/discussion-sessions/${sessionId}/events?bot_id=${encodeURIComponent(botId)}`,

  // Memory (C.5.5): every route requires an explicit X-Bot-Id actor.
  memories: (
    query: { owner_bot_id?: string; project_id?: string; visibility?: "private" | "project" | "run" },
    botId: string,
  ) => {
    const params = new URLSearchParams();
    if (query.owner_bot_id) params.set("owner_bot_id", query.owner_bot_id);
    if (query.project_id) params.set("project_id", query.project_id);
    if (query.visibility) params.set("visibility", query.visibility);
    const suffix = params.toString() ? `?${params.toString()}` : "";
    return req(`/memory/records${suffix}`, { headers: botHeader(botId) });
  },
  createMemory: (body: import("./types").MemoryCreate, botId: string) =>
    req("/memory/records", { method: "POST", headers: botHeader(botId), body: JSON.stringify(body) }),
  publishMemory: (memId: string, expectedVersion: number, botId: string) =>
    req(`/memory/records/${encodeURIComponent(memId)}/publish`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify({ expected_version: expectedVersion }),
    }),

  // Module acceptance / defects (C.5.7) require X-Bot-Id.
  moduleAcceptances: (runId: string, botId: string) =>
    req(`/runs/${runId}/module-acceptances`, { headers: botHeader(botId) }),
  defects: (runId: string, botId: string) =>
    req(`/runs/${runId}/defects`, { headers: botHeader(botId) }),

  // Rework closed loop (RW-10/RW-11). Reads are read-only projections; no
  // call here schedules, executes or resolves a problem implicitly.
  reworks: (runId: string) => req(`/runs/${runId}/reworks`),
  inspectRework: (runId: string, actor: string) => req(`/runs/${runId}/reworks/inspect`, {
    method: "POST", headers: { "X-Actor": actor }, body: "{}",
  }),
  proposeTaskRevision: (runId: string, proposal: unknown) => req(`/runs/${runId}/task-revisions`, {
    method: "POST", headers: { "X-Actor": "owner" }, body: JSON.stringify(proposal),
  }),
  rework: (problemId: string) => req(`/problems/${problemId}`),
  reworkPreview: (problemId: string) =>
    req(`/problems/${problemId}/route-preview`, { method: "POST", body: "{}" }),
  reportRework: (runId: string, body: unknown, botId: string) =>
    req(`/runs/${runId}/problems`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  diagnoseRework: (problemId: string, body: unknown, botId: string) =>
    req(`/problems/${problemId}/diagnoses`, {
      method: "POST",
      headers: botHeader(botId),
      body: JSON.stringify(body),
    }),
  decideRework: (problemId: string, body: unknown, actor: string) =>
    req(`/problems/${problemId}/decisions`, {
      method: "POST",
      headers: { "X-Actor": actor },
      body: JSON.stringify(body),
    }),
  executeRework: (problemId: string, body: unknown, actor: string) =>
    req(`/problems/${problemId}/execute`, {
      method: "POST",
      headers: { "X-Actor": actor },
      body: JSON.stringify(body),
    }),
  approveSingleTaskAuthorization: (problemId: string, body: unknown, actor: string) =>
    req(`/problems/${problemId}/single-task-authorizations`, {
      method: "POST",
      headers: { "X-Actor": actor },
      body: JSON.stringify(body),
    }),
  startSingleTaskExecution: (problemId: string, body: { expected_revision: number; authorization_id: string }, actor: string, idempotencyKey: string) =>
    req(`/problems/${problemId}/single-task-executions`, {
      method: "POST",
      headers: { "X-Actor": actor, "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ ...body, idempotency_key: idempotencyKey }),
    }),
  revokeSingleTaskAuthorization: (problemId: string, authorizationId: string, body: unknown, actor: string) =>
    req(`/problems/${problemId}/single-task-authorizations/${encodeURIComponent(authorizationId)}/revoke`, {
      method: "POST",
      headers: { "X-Actor": actor },
      body: JSON.stringify(body),
    }),
  reconcileRework: (problemId: string, body: unknown, actor: string) =>
    req(`/problems/${problemId}/reconcile`, {
      method: "POST",
      headers: { "X-Actor": actor },
      body: JSON.stringify(body),
    }),
  reverifyRework: (problemId: string, body: unknown, actor: string) =>
    req(`/problems/${problemId}/reverify`, {
      method: "POST",
      headers: { "X-Actor": actor },
      body: JSON.stringify(body),
    }),
  verifyRework: (problemId: string, body: unknown, actor: string) =>
    req(`/problems/${problemId}/verifications`, {
      method: "POST",
      headers: { "X-Actor": actor },
      body: JSON.stringify(body),
    }),
  requestIndependentVerification: (problemId: string, body: unknown, actor: string) =>
    req(`/problems/${problemId}/independent-verification`, {
      method: "POST",
      headers: { "X-Actor": actor },
      body: JSON.stringify(body),
    }),
  authorizeReverify: (problemId: string, body: unknown, actor: string) =>
    req(`/problems/${problemId}/reverify-authorization`, {
      method: "POST",
      headers: { "X-Actor": actor },
      body: JSON.stringify(body),
    }),
};

export const CONTROL_ENABLED: Record<string, string[]> = {
  retry: ["needs_human", "failed"],
  skip: ["pending", "ready", "running", "verifying", "failed", "needs_human", "blocked"],
  "force-pass": ["needs_human", "failed"],
  pause: ["pending", "ready", "running", "verifying", "failed", "needs_human", "blocked"],
  resume: ["pending", "ready", "running", "verifying", "failed", "needs_human", "blocked"],
  takeover: ["pending", "ready", "running", "verifying", "failed", "needs_human", "blocked"],
  "submit-takeover": ["pending", "ready", "running", "verifying", "failed", "needs_human", "blocked"],
};

export function controlEnabled(action: string, state: string): boolean {
  return (CONTROL_ENABLED[action] || []).includes(state);
}
