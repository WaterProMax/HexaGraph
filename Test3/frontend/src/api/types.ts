/**
 * Contract types (contracts C.4). Field names match the backend exactly; do not
 * invent parallel shapes. Secret values never appear here — `secret_ref` is an
 * environment-variable name only.
 */

export type GrantStatus = "active" | "stale" | "revoked" | "consumed";

export type ProjectStorage = {
  default_root: string; path: string; parent: string | null;
  roots: string[]; directories: { name: string; path: string }[];
  selectable: boolean; reason: string; truncated: boolean;
};

export type LocalServiceConfig = {
  name: string;
  runtime: "node" | "fastapi" | "flask" | "streamlit" | "python" | "static" | "go" | "rust" | "dotnet" | "maven" | "php";
  cwd?: string; entry?: string; script?: string; port?: number; health_path?: string;
  required_env?: string[]; startup_timeout?: number; packages?: string[];
};
export type LocalRunConfig = { version: 1; services: LocalServiceConfig[] };
export type LocalRunStatus = {
  status: "stopped" | "analyzing" | "preparing" | "starting" | "running" | "stopping" | "prepared" | "failed" | "interrupted";
  available: boolean; reason: string; error: string; source: string;
  config: LocalRunConfig | null; config_hash: string; source_hash: string;
  missing_env: string[]; analysis_stale?: boolean;
  analysis?: { source: string; languages: string[]; summary: string; blockers: string[]; analyzed_at?: string; model_slot?: string } | null;
  services: { name: string; runtime: string; url: string; port: number; status: string }[];
  logs: { time: string; service: string; text: string }[];
};
export type LocalRunConfirmation = {
  confirm_local_execution: boolean; config_hash: string; source_hash: string; reanalyze?: boolean;
};

export type ProjectRepository = {
  project_id: string;
  directory: string;
  repo_path: string;
  abbreviation: string;
  slug: string;
  git_branch: string;
  remote_url: string;
  branch_url: string;
  sync: { status: "pending" | "syncing" | "synced" | "failed"; sha?: string; verified_at?: string; error?: string };
  environment: { status: string; python?: string; languages?: string[] };
  development_environment?: {
    status: "not_configured" | "preparing" | "verified" | "incomplete";
    languages: string[]; automation_active: boolean;
    run_id?: string; workspace?: string; verified_at?: string | null;
  };
  branches: { name: string; sha: string }[];
  commits: { sha: string; parents: string[]; authored_at: string; author: string; subject: string; refs: string }[];
};

export type BotSkillBinding = {
  skill_id: string;
  pinned_version: string;
};

export type BotInstance = {
  bot_id: string;
  display_name: string;
  role_template: string;
  provider_ref: string;
  model: string;
  slot: string;
  secret_ref: string;
  tool_policy: string[];
  skill_bindings: BotSkillBinding[];
  token_budget: number | null;
  status: "active" | "archived";
  /** Read-only: a provider key is stored server-side (the key itself is never returned). */
  has_api_key?: boolean;
};

export type BotCreate = {
  display_name: string;
  role_template: string;
  provider_ref: string;
  model: string;
  slot: string;
  secret_ref: string;
  tool_policy?: string[];
  skill_bindings?: BotSkillBinding[];
  token_budget?: number | null;
  /** Write-only provider key; the server stores it encrypted and never returns it. */
  api_key?: string;
};

export type BotPatch = {
  display_name?: string;
  provider_ref?: string;
  model?: string;
  slot?: string;
  secret_ref?: string;
  tool_policy?: string[];
  skill_bindings?: BotSkillBinding[];
  token_budget?: number | null;
  /** Write-only; omit to keep the stored key, empty string removes it. */
  api_key?: string;
};

export type SkillDefinition = {
  skill_id: string;
  version: string;
  description_md: string;
  allowed_tool_refs: string[];
};

export type ExecutionGrant = {
  grant_id: string;
  run_id: string;
  execution_profile: "granted_v1";
  task_codes: string[];
  approved_baseline_hashes: Record<string, string>;
  repo_remote: string;
  repo_owner: string;
  repo_name: string;
  base_branch: string;
  feature_branch: string;
  allowed_tool_refs: string[];
  status: GrantStatus;
  github_pr_url: string | null;
  created_at: string;
};

export type ExecutionProfile = {
  run_id: string;
  execution_profile: string;
  approved_baseline_hashes: Record<string, string>;
  execution_safety_ready: boolean;
};

export type ReviewBallot = {
  reviewer_bot_id: string;
  proposal_id: string;
  scores: Record<string, number>;
  score_justification: Record<string, string>;
  hard_gate_results: Record<string, boolean>;
  dissent_items: string[];
};

export type DecisionPackage = {
  decision_id: string;
  session_id: string;
  requirement_snapshot_hash: string;
  proposal_ids: string[];
  dissent_items: string[];
  hard_gate_summary: Record<string, boolean>;
  body_md: string;
  sha256: string;
};

export type DiscussionSessionStatus =
  | "draft"
  | "grouping"
  | "round1_independent"
  | "cross_review"
  | "round_n_revise"
  | "converged_pending_human"
  | "approved"
  | "rejected"
  | "budget_exhausted"
  | "terminated";

export type DiscussionBudget = {
  max_rounds: number;
  max_tokens: number | null;
  max_wallclock_seconds: number | null;
  /** `null` keeps the legacy hard-gates-only convergence rule. */
  score_gap_threshold: number | null;
};

export type DiscussionIntervention = {
  id: string;
  revision: number;
  round_no: number;
  text: string;
  actor: string;
  created_at: string;
  effective_after: number;
};

export type DiscussionRoundEndReason = {
  kind: "manual";
  text: string;
  round_no: number;
  actor: string;
  revision: number;
};

export type DesignReviewProgress = {
  role?: "review_arch" | "review_quality";
  reviewer: string;
  dimension: string;
  score: number;
  opinions: Array<Record<string, unknown>>;
};

export type DiscussionDesignProgress = {
  status: "running" | "awaiting_confirmation" | "failed" | "blocked";
  step: "spec" | "architect" | "check" | "review_arch" | "review_quality" | "";
  attempt: number;
  message: string;
  error_category?: string | null;
  errors?: string[];
  reviews?: DesignReviewProgress[];
  started_at?: string;
  updated_at?: string;
};

export type DiscussionWorkflow = {
  stage: string;
  status?: string;
  run_id?: string | null;
  spec_approved?: boolean;
  design_approved?: boolean;
  plan_approved?: boolean;
  blocked?: Array<{ code: string; detail: string }>;
  /** Authoritative, persisted design-generation state; polled through GET /runs/{id}. */
  design_progress?: DiscussionDesignProgress;
};

export type DiscussionSession = {
  session_id: string;
  project_id: string;
  leader_bot_id: string;
  participant_bot_ids: string[];
  status: DiscussionSessionStatus;
  current_round: number;
  budget: DiscussionBudget;
  requirement_snapshot_hash: string;
  decision_package: DecisionPackage | null;
  requirement_text: string;
  previous_session_id: string | null;
  resolution_comment: string | null;
  paused: boolean;
  created_at: string;
  control_revision?: number;
  pause_requested?: boolean;
  control_epoch?: number;
  checkpoint?: Record<string, unknown>;
  interventions?: DiscussionIntervention[];
  round_end_reason?: DiscussionRoundEndReason | null;
  /** Read-only workflow projection; present on session reads from the server. */
  workflow?: DiscussionWorkflow;
};

export type DiscussionSessionCreate = {
  leader_bot_id: string;
  participant_bot_ids: string[];
  requirement_snapshot: string;
  budget?: Partial<DiscussionBudget>;
  previous_session_id?: string;
};

export type DiscussionMessageKind = "system" | "proposal" | "review" | "leader" | "user";

/** One append-only timeline entry. Proposal bodies never appear here. */
export type DiscussionMessage = {
  session_id: string;
  seq: number;
  kind: DiscussionMessageKind;
  bot_id: string | null;
  round: number;
  payload: Record<string, any>;
  created_at: string;
};

export type DiscussionTimelineItem =
  | { type: "message"; message: DiscussionMessage }
  | { type: "divider"; key: string; text: string };

/** One proposal as returned by `GET /discussion-sessions/{sid}/proposals`. */
export type DiscussionProposal = {
  proposal_id: string;
  author_bot_id: string;
  round: number;
  sealed: boolean;
  body_md: string | null;
};

export type ModuleAcceptance = {
  acceptance_id: string;
  run_id: string;
  module_id: string;
  task_codes: string[];
  status: "pending" | "accepted" | "rejected";
  evidence_uris: string[];
  reviewer: string;
  comment: string;
};

export type DefectRecord = {
  defect_id: string;
  run_id: string;
  task_code: string;
  module_id: string;
  related_requirement_id: string | null;
  evidence_uris: string[];
  status: "open" | "reopened" | "resolved";
  detail: string;
};

/** P2–P5 error body: `{"error_category", "detail"}`. */
export type ErrorBody = {
  error_category?: string;
  detail?: string;
};

/** Step kinds recorded per attempt and pushed on the run event bus. */
export type ExecutionStepKind = "llm" | "tool" | "granted_command";

/** Where a task attempt actually ran. `""` means "not recorded yet". */
export type ExecutionPath = "legacy_tool_agent" | "granted_v1" | "simulated" | "";

/** One model call, tool execution or granted command. */
export type ExecutionStep = {
  step: number;
  kind: ExecutionStepKind;
  name: string;
  status: string;
  started_at: string;
  ended_at: string;
  duration_ms: number;
  model: string;
  slot: string;
  tokens_in: number;
  tokens_out: number;
  finish_reason: string;
  input_summary: string;
  output_summary: string;
  error: string | null;
  truncated: boolean;
};

/** Lightweight last-step view included in list/monitor payloads. */
export type ExecutionStepSummary = {
  kind: string;
  name: string;
  status: string;
  duration_ms: number;
};

/** One attempt with frozen context hashes plus its recorded steps. */
export type ExecutionAttempt = {
  attempt_id: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  role: string;
  context_hash: string;
  memory_context_hash: string;
  manual_revision: number;
  skill_bundle_hash: string;
  commit: string;
  context_injected: boolean;
  execution_path: ExecutionPath;
  steps: ExecutionStep[];
};

/** `GET /api/runs/{run_id}/plan-schedule` — current plan CPM in points, not hours. */
export type PlanScheduleTask = {
  code: string;
  title: string;
  points: number;
  depends_on: string[];
  role: string;
  es: number;
  ef: number;
  ls: number;
  lf: number;
  slack: number;
  on_critical_path: boolean;
};

export type PlanSchedule = {
  span: number;
  unit: "points" | string;
  critical_path: string[];
  tasks: PlanScheduleTask[];
};

/** `GET /api/runs/{run_id}/tasks/{task_code}/execution-trace`. */
export type ExecutionTrace = {
  run_id: string;
  task_code: string;
  role: string;
  execution_path: ExecutionPath;
  context_injected: boolean;
  current_attempt_id: string;
  attempts: ExecutionAttempt[];
};

/** A1 dispatch overlay: a classroom-visible annotation on the run task.
 * Execution and role memory stay role-scoped (`run_id + task_code + role`);
 * the assignee never changes model slots or the scheduler. */
export type TaskAssignment = {
  assignee_bot_id: string;
  assignee_display_name: string;
  assigned_by_bot_id: string;
  assigned_at: string;
  revision: number;
  source?: "manual" | "auto";
};

export type TaskAssignmentUpdate = {
  /** null clears the overlay. */
  assignee_bot_id: string | null;
  /** Task-level revision (same CAS source as task control). */
  expected_revision: number;
};

/** Mirrors `GET /api/runs/{run_id}/tasks` elements (state enum, not `succeeded`). */
export type RunTask = {
  code: string;
  state: string;
  card?: { title?: string; depends_on?: string[]; role?: string; [key: string]: unknown };
  evidence?: Array<Record<string, unknown>>;
  revision?: number;
  assignment?: TaskAssignment | null;
  [key: string]: unknown;
};

export type MonitorTask = {
  code: string;
  title: string;
  state: string;
  status: "done" | "running" | "failed" | "blocked" | "pending" | "skipped" | string;
  role: string;
  slot: string;
  model: string;
  module: string;
  parent: string;
  points: number;
  tokens_used: number;
  repair_rounds: number;
  last_error: string;
  blocked_by: string[];
  waiting_on: string[];
  evidence_count: number;
  review_issue_count: number;
  revision: number;
  paused: boolean;
  needs_reconciliation?: boolean;
  duration_seconds: number | null;
  /** I0 trace summary — counts only; step I/O stays behind `executionTrace()`. */
  execution_path: ExecutionTrace["execution_path"];
  context_injected: boolean;
  execution_step_count: number;
  last_execution_step: ExecutionStepSummary | null;
  /** A1 dispatch overlay summary; null when unassigned. */
  assignee_bot_id: string | null;
  assignee_display_name: string | null;
  /** Set when the task was auto-skipped and left for final acceptance. */
  deferred_to_tester?: boolean;
  skip_reason?: string;
};

export type MonitorPackage = {
  code: string;
  title: string;
  module: string;
  total: number;
  done: number;
  running: number;
  failed: number;
  blocked: number;
  pending: number;
  skipped: number;
  progress: number;
};

export type MonitorAgent = {
  role: string;
  slot: string;
  model: string;
  total: number;
  done: number;
  failed: number;
  running: number;
  blocked: number;
  pending: number;
  success_rate: number;
  completion_rate: number;
  tokens_used: number;
  avg_repair_rounds: number;
  avg_task_seconds: number | null;
  fallback_count: number;
  failure_reasons: Array<{ reason: string; count: number }>;
};

export type MonitorRunSummary = {
  id: string;
  project_id: string;
  status: string;
  stage: string;
  paused: boolean;
  revision: number;
  tokens_used: number;
  event_count: number;
  task_count: number;
  state_counts: Record<string, number>;
  total: number;
  done: number;
  running: number;
  failed: number;
  blocked: number;
  pending: number;
  skipped: number;
  progress: number;
  repair_rounds: number;
  fallback_count: number;
  fallback_by_slot: Record<string, number>;
  first_event_at: string;
  last_event_at: string;
  elapsed_seconds: number | null;
  deferred_count?: number;
};

export type AutonomyMode = "confirm" | "full";

export type PermissionRequestItem = {
  id: string;
  task_code: string;
  summary: string;
  argv_display: string;
  status: string;
  created_at: string;
};

/** Aggregate returned by `GET /api/runs/{run_id}/monitor`. */
export type MonitorSnapshot = {
  generated_at: string;
  run: MonitorRunSummary;
  work_packages: MonitorPackage[];
  tasks: MonitorTask[];
  agents: MonitorAgent[];
};
/** Task/role scoped memory (M). No bot identity is stored. */
export type TaskRole = "coder" | "tester";

export type ContextSectionView = {
  kind: string;
  source_id: string;
  source_version: string;
  text: string;
  sha256: string;
  summary?: string;
};

export type TaskRoleSourceRef = { kind: string; ref: string; sha256: string };

export type TaskRoleSnapshot = {
  text: string;
  sources: TaskRoleSourceRef[];
  matcher_version: string;
};

export type TaskRoleMemory = {
  run_id: string;
  project_id: string;
  task_code: string;
  role: TaskRole;
  revision: number;
  manual_text: string;
  manual_updated_by: string | null;
  manual_updated_at: string | null;
  role_snapshot: TaskRoleSnapshot;
  manual_section: ContextSectionView | null;
  role_section: ContextSectionView;
  context_hash: string;
  frozen: boolean;
  frozen_context: Record<string, unknown>;
  effective: "current" | "next_attempt";
};

export type TaskRoleMemoryUpdate = {
  expected_revision: number;
  manual_text: string;
};

/** Memory (C.4 / C.5.5). Bodies never contain secret plaintext. */
export type MemorySource = { kind: string; ref: string; sha: string };

export type MemoryVisibility = "private" | "project" | "run";
export type MemoryStatus = "pending" | "published" | "superseded";

export type MemoryRecord = {
  mem_id: string;
  owner_bot_id: string;
  project_id: string | null;
  visibility: MemoryVisibility;
  version: number;
  status: MemoryStatus;
  sources: MemorySource[];
  body: Record<string, unknown>;
  title: string;
  run_id: string | null;
  promoted_by?: string | null;
  promoted_at?: string | null;
};

export type MemoryCreate = {
  owner_bot_id: string;
  project_id?: string | null;
  visibility: MemoryVisibility;
  sources: MemorySource[];
  body: Record<string, unknown>;
  title?: string;
  run_id?: string | null;
};

export type ProjectMembership = {
  project_id: string;
  bot_id: string;
  role_in_project: string;
  is_leader: boolean;
};

export type MembershipCreate = {
  bot_id: string;
  role_in_project: string;
  is_leader?: boolean;
};

/** One turn of a bot chat; the history lives in the browser. */
export type ChatMessage = { role: "user" | "assistant"; content: string };

/** Reply of `POST /bots/{id}/chat`; `files_omitted` appears when library files did not fit. */
export type ChatReply = { reply: string; model: string; files_omitted?: number };

/** A text file in a bot's library (the content stays on the server). */
export type BotFile = { file_id: string; filename: string; chars: number; created_at: string };

export type BotFileLibrary = { items: BotFile[]; used_chars: number; budget_chars: number };
