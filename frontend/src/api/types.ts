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
  delivery?: { kind: "wechat" | "electron"; issues: string[]; root?: string; pages?: string[]; tool_available?: boolean };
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

export type ProductVerificationCheckKey =
  | "build" | "start" | "probe" | "business" | "persistence" | "evidence" | "cleanup";
export type ProductVerificationCheckState =
  | "passed" | "failed" | "unrun" | "unrun_pending" | "running"
  | "unverified" | "stale" | "read_failure";
export type ProductVerificationChecks =
  Partial<Record<ProductVerificationCheckKey, ProductVerificationCheckState>>;
export type ProductVerificationSuiteBinding = {
  source: "run" | "env" | "none" | string;
  display_name: string | null;
  available: boolean;
  availability: "available" | "missing" | "permission_denied" | "invalid" | "none" | string;
  error?: string | null;
};
export type ProductVerificationSignoffHistorical = {
  exists?: boolean;
  status?: string | null;
  pass?: boolean | null;
  label?: string | null;
  source?: "automation" | "manual" | string | null;
  automatic?: boolean;
  actor?: string | null;
  gate_id?: string | null;
  resolved_at?: string | null;
  bound?: boolean;
  linked?: boolean;
  basis?: string | null;
};
export type ProductVerificationSignoff = {
  state: "signed" | "pending" | "rejected" | "overridden" | "unsigned" | "unverified";
  label: string;
  summary?: string | null;
  next_step?: string | null;
  scope_note?: string | null;
  binding_basis?: string | null;
  historical?: ProductVerificationSignoffHistorical | null;
  gate_id?: string | null;
  gate_status?: string | null;
  actor?: string | null;
  source?: "automation" | "manual" | string | null;
  automatic?: boolean;
  linked?: boolean;
  current?: { plan_version?: number; spec_hash?: string };
  bound?: { plan_version?: number; spec_hash?: string } | null;
  pass?: boolean | null;
  reason?: string | null;
};
export type ProductVerificationHistoryItem = {
  run_id?: string;
  round: string;
  recorded_at?: string;
  status?: string;
  checks?: ProductVerificationChecks;
  errors?: string[];
  plan_version?: number;
  spec_hash?: string;
  candidate_digest?: string;
  suite_digest?: string;
  suite_display_name?: string | null;
  round_dir?: string | null;
  evidence_passed?: boolean;
  source?: string;
};
export type ProductVerificationHistoryState = {
  status: "empty" | "available" | "unavailable" | string;
  reason?: string | null;
};
export type ProductVerificationView = {
  run_id?: string;
  status?: "passed" | "failed" | "unverified" | "unrun" | string;
  reason?: string;
  checks?: ProductVerificationChecks;
  errors?: string[];
  round_dir?: string;
  spec_hash?: string;
  plan_version?: number;
  candidate_digest?: string;
  suite_digest?: string;
  suite_source?: "run" | "env" | "none" | string | null;
  suite_display_name?: string | null;
  generated_at?: string;
  freshness?: "current" | "stale" | "unknown" | string;
  freshness_reason?: string | null;
  freshness_next_step?: string | null;
  current?: {
    plan_version?: number;
    spec_hash?: string;
    candidate_digest?: string;
    suite_digest?: string;
    suite_source?: string | null;
    suite_display_name?: string | null;
  };
  signoff?: ProductVerificationSignoff;
  suite_binding?: ProductVerificationSuiteBinding;
  history?: ProductVerificationHistoryItem[];
  history_state?: ProductVerificationHistoryState;
};
export type ProductVerificationStart = {
  suite_path?: string; spec_hash?: string; output_root?: string;
  confirm_browser_verification: boolean;
};

export type ProjectReview = { revision: string; head: string; branch: string; files: string[]; diff: string };
export type ProjectRepository = {
  changes?: { count: number; head: string };
  progress?: { done: number; total: number; accepted: boolean; passed: number; checks: number };
  project_id: string;
  directory: string;
  repo_path: string;
  abbreviation: string;
  slug: string;
  git_branch: string;
  remote_url: string;
  branch_url: string;
  sync: { status: "pending" | "syncing" | "synced" | "failed"; sha?: string; verified_at?: string; error?: string };
  environment: { status: string; kind?: string; python?: string; languages?: string[] };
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
  /** Review responsibility; null follows the role template default. */
  primary_dimension?: PrimaryDimension | null;
  /** Read-only: a provider key is stored server-side (the key itself is never returned). */
  has_api_key?: boolean;
};

export type PrimaryDimension = "value" | "feasibility" | "testability" | "clarity";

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
  primary_dimension?: PrimaryDimension | null;
  /** Write-only provider key; the server stores it encrypted and never returns it. */
  api_key?: string;
};

export type BotPatch = {
  display_name?: string;
  role_template?: string;
  provider_ref?: string;
  model?: string;
  slot?: string;
  secret_ref?: string;
  tool_policy?: string[];
  skill_bindings?: BotSkillBinding[];
  token_budget?: number | null;
  primary_dimension?: PrimaryDimension | null;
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

export type ScopeSource = {
  source_type: "user_original" | "user_supplement" | "user_edit" | "model_inferred" | "bot_challenge";
  source_id: string;
  excerpt: string;
  document_id?: string | null;
};

export type ScopeResolution = {
  question_item_id: string;
  source: ScopeSource;
  resolved_content: string;
  answer_status: "complete" | "partial";
  remaining_question: string;
  resolved_in_version?: number | null;
};

export type RequirementScopeItem = {
  item_id: string;
  kind: "R" | "X" | "A" | "Q";
  text: string;
  source: ScopeSource;
  blocking: boolean;
  blocking_reason: string;
  disposition: string;
  resolution?: ScopeResolution | null;
  resolves_question_ids?: string[];
  replaces_item_id?: string | null;
  history?: Array<Record<string, unknown>>;
};

export type CompletionCondition = {
  condition_id: string;
  item_id: string;
  question: string;
  evidence_types: string[];
  minimum_required: boolean;
  blocking: boolean;
  stage: "round" | "final_spec" | string;
};

export type RequirementScope = {
  version: number;
  status: "pending" | "clarifying" | "ready" | "failed" | "adopted" | string;
  original_requirement: string;
  original_message_id: string;
  items: RequirementScopeItem[];
  conditions: CompletionCondition[];
  supplements: Array<{ supplement_id: string; text: string; created_at: string; actor: string; used_in_version?: number | null }>;
  parent_version?: number | null;
  change_summary: { added: string[]; removed: string[]; changed: string[]; unresolved: string[] };
  prompt_version: number;
  created_by: string;
  created_at: string;
  adopted_at?: string | null;
  adopted_by?: string | null;
  error?: string | null;
  generation: number;
};

export type ConditionEvidence = {
  artifact_kind: string;
  artifact_id: string;
  section: string;
  excerpt: string;
};

export type ConditionResult = {
  condition_id: string;
  verdict: "pass" | "fail" | "insufficient" | "user_decision";
  evidence: ConditionEvidence[];
  rationale: string;
};

export type RequirementReportItem = {
  condition_id: string;
  item_id: string;
  kind: "R" | "X" | "A" | "Q";
  requirement: string;
  question: string;
  blocking: boolean;
  status: "missing" | "pass" | "fail" | "insufficient" | "user_decision" | string;
  evidence: ConditionEvidence[];
  reasons: string[];
};

export type RequirementReport = {
  protocol_version: number;
  boundary_version?: number;
  round?: number;
  stage?: string;
  ready: boolean;
  items: RequirementReportItem[];
  blocking_item_ids?: string[];
  user_decisions?: Array<{ item_id?: string; condition_id?: string; question: string }>;
  post_review_blocked?: boolean;
  post_review_issues?: Array<{ category?: string; target?: string; reason?: string }>;
  scope_safety_issues?: string[];
  scope_revalidation_required?: boolean;
  limit_reached?: boolean;
  recommended_action?: string;
  decision_body_sha256?: string;
  generated_at?: string;
  budget_handoff?: boolean;
  budget_snapshot?: Record<string, unknown>;
};

export type ReviewBallot = {
  reviewer_bot_id: string;
  proposal_id: string;
  scores: Record<string, number>;
  score_justification: Record<string, string>;
  hard_gate_results: Record<string, boolean>;
  dissent_items: string[];
  boundary_version?: number | null;
  condition_results?: ConditionResult[];
  boundary_challenges?: Array<{ item_id: string; challenge: string; severity: string; requires_user: boolean; evidence?: string }>;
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

export type DecisionRevisionStatus =
  | "pending"
  | "approved"
  | "changes_requested"
  | "rejected"
  | "superseded";

export type DecisionRevision = {
  revision: number;
  package: DecisionPackage;
  status: DecisionRevisionStatus;
  comment: string | null;
  created_at: string;
  resolved_at: string | null;
  lint_report: Record<string, any> | null;
  post_review_summary: NonNullable<DiscussionSession["post_review_summary"]>;
};

export type DiscussionSessionStatus =
  | "draft"
  | "grouping"
  | "round1_independent"
  | "cross_review"
  | "awaiting_scope_decision"
  | "round_n_revise"
  | "converged_pending_human"
  | "approved"
  | "rejected"
  | "budget_exhausted"
  | "terminated";

export type BudgetApprovalRequest = {
  request_id: string;
  plan_hash: string;
  expected_revision: number;
  expected_run_limit: number;
  additional_run_tokens: number;
  additional_task_tokens: Record<string, number>;
  reason: string;
  confirm_budget_increase: boolean;
};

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

export type DesignDiagnostic = {
  code?: string;
  category?: string;
  message?: string;
  object?: string;
  field_path?: string;
  evidence?: string[];
  constraint?: string;
  related_modules?: string[];
  related_interfaces?: string[];
  suggested_scope?: string[];
};

export type DiscussionDesignProgress = {
  status: "running" | "awaiting_confirmation" | "failed" | "blocked";
  step: "spec" | "architect" | "check" | "review_arch" | "review_quality" | "";
  attempt: number;
  message: string;
  error_category?: string | null;
  errors?: string[];
  diagnostics?: DesignDiagnostic[];
  rework_used?: number;
  max_rewrites?: number;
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
  /** Leader planning v2 versioned progress and gate-readable summary. */
  plan_progress?: Record<string, any>;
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
  decision_revisions?: DecisionRevision[];
  human_round_extensions?: Array<Record<string, any>>;
  tokens_used?: number;
  elapsed_seconds?: number;
  tokens_by_phase?: Record<string, number>;
  discussion_mode?: "standard" | "two_bot_advisory";
  proposer_bot_ids?: string[];
  execution_snapshot?: Record<string, any>;
  requirement_text: string;
  previous_session_id: string | null;
  resolution_comment: string | null;
  paused: boolean;
  created_at: string;
  control_revision?: number;
  pause_requested?: boolean;
  control_epoch?: number;
  checkpoint?: Record<string, unknown>;
  post_review_summary?: Array<{
    reviewer_bot_id: string;
    approved: boolean;
    blocking_issues: Array<{ category: string; target: string; reason: string }>;
    non_blocking_notes: string[];
    dimension_verdicts: Record<string, string>;
    summary: string;
  }>;
  interventions?: DiscussionIntervention[];
  round_end_reason?: DiscussionRoundEndReason | null;
  /** Read-only workflow projection; present on session reads from the server. */
  workflow?: DiscussionWorkflow;
  protocol_version?: number;
  planning_version?: number;
  planning_product_reviewer_bot_id?: string;
  planning_technical_reviewer_bot_id?: string;
  repository_analysis_authorization?: {
    authorized?: boolean;
    decision?: string;
    authorized_by?: string;
    authorized_at?: string;
    reason?: string;
    question?: string;
    included_scope?: string[];
    excluded_scope?: string[];
    scope_version?: string;
  };
  requirement_scope?: RequirementScope | null;
  scope_versions?: RequirementScope[];
  adopted_scope_version?: number | null;
  scope_adoptions?: Array<Record<string, unknown>>;
  requirement_report?: RequirementReport | null;
  final_requirement_report?: RequirementReport | null;
};

export type DiscussionSessionCreate = {
  leader_bot_id: string;
  participant_bot_ids: string[];
  requirement_snapshot: string;
  budget?: Partial<DiscussionBudget>;
  previous_session_id?: string;
  planning_version?: 1 | 2;
  planning_product_reviewer_bot_id?: string;
  planning_technical_reviewer_bot_id?: string;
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

/** Rework closed-loop contracts (RW-11). Mirrors backend `schemas/rework.py`. */
export type ReworkProblemState =
  | "reported"
  | "diagnosing"
  | "needs_triage"
  | "planned"
  | "needs_decision"
  | "fixing"
  | "reverifying"
  | "deferred"
  | "rejected"
  | "resolved"
  | "accepted_risk";

export type ReworkRoute =
  | "discussion_revision"
  | "spec_change"
  | "design_change"
  | "plan_rework"
  | "task_repair"
  | "test_repair"
  | "environment_retry"
  | "merge_resolution"
  | "wait_dependency"
  | "manual_triage";

export type ReworkArtifactKind = "SPEC" | "DESIGN" | "PLAN" | "task" | "check" | "file" | "module" | "discussion";

export type ReworkArtifactRef = {
  kind: ReworkArtifactKind;
  id: string;
  version?: string;
  content_hash?: string;
};

export type ReworkProblem = {
  problem_id: string;
  run_id: string;
  project_id: string;
  kind: string;
  workflow_state: ReworkProblemState;
  severity: "blocker" | "major" | "minor" | "info";
  title: string;
  detail: string;
  source_refs: ReworkArtifactRef[];
  source_attempt: string;
  baseline_hashes: Record<string, string>;
  observed_commit: string;
  evidence_refs: string[];
  signature: string;
  revision: number;
  schema_version: number;
  task_code: string | null;
  module_id: string;
  related_requirement_id: string | null;
  legacy_unbound: boolean;
  latest_diagnosis_id?: string;
  latest_decision_id?: string;
  latest_execution_id?: string;
  route_plan?: ReworkRoutePlan | null;
  pending_findings?: ReworkPendingFinding[];
  created_at: string;
  updated_at: string;
};

export type ReworkImpact = {
  redo: string[];
  reverify: string[];
  wait: string[];
  unaffected: string[];
  unknown: string[];
  reasons: Record<string, string>;
  paths: { to: string; via: string; relation: string; depth: number; bucket: string }[];
  target_refs: ReworkArtifactRef[];
};

export type ReworkRoutePlan = {
  rule_id: string;
  route: ReworkRoute;
  target_refs: ReworkArtifactRef[];
  owner_role: string;
  impact: ReworkImpact;
  required_approvals: string[];
  resume_checks: ReworkArtifactRef[];
  reason: string;
  input_revision: number;
  baseline_hashes: Record<string, string>;
  policy_version: string;
  auto_executable: boolean;
  rule_hits: string[];
};

export type ReworkDiagnosis = {
  diagnosis_id: string;
  problem_id: string;
  candidate_kind: string;
  violations: string[];
  target_candidates: ReworkArtifactRef[];
  facts: string[];
  unknowns: string[];
  suggested_route: ReworkRoute | null;
  model_ref: string;
  bot_id: string;
  policy_version: string;
  created_at: string;
};

export type ReworkFindingAdjudication = {
  finding_id: string;
  action: "accept_risk" | "dismiss" | "supply_evidence" | "request_contract_change" | "retry";
  reason: string;
  evidence_items?: Array<Record<string, unknown>>;
};

export type ReworkPendingFinding = {
  finding_id: string;
  status: string;
  disposition?: string;
  verification_status?: string;
  blocking?: boolean;
  kind?: string;
  text?: string;
  contract_ref?: string;
  relative_path?: string;
  location?: string;
  expected?: string;
  actual?: string;
  evidence_items?: Array<Record<string, unknown>>;
  evidence_refs?: string[];
};

export type ReworkDecision = {
  decision_id: string;
  problem_id: string;
  route: ReworkRoute;
  target_refs: ReworkArtifactRef[];
  actor: string;
  actor_kind: "human" | "bot" | "system" | "policy";
  reason: string;
  decision: "approve" | "reject" | "defer" | "request_evidence";
  expected_revision: number;
  approvals: string[];
  candidate_id: string;
  revision: number;
  finding_adjudications?: ReworkFindingAdjudication[];
  created_at: string;
};

export type ReworkExecution = {
  execution_id: string;
  problem_id: string;
  decision_id: string;
  repair_task_codes: string[];
  attempt_ids: string[];
  candidate_id: string;
  generation: string;
  round: number;
  status: "pending" | "running" | "succeeded" | "failed" | "cancelled" | "unknown";
  error: string;
  created_at: string;
  updated_at: string;
};

export type ReworkVerification = {
  verification_id: string;
  problem_id: string;
  rework_id: string;
  check_id: string;
  task_code: string;
  attempt_id: string;
  baseline_hashes: Record<string, string>;
  input_fingerprint: string;
  integration_sha: string;
  evidence_refs: string[];
  result: "passed" | "failed" | "skipped" | "unknown";
  reviewer: string;
  reviewer_kind: "human" | "bot" | "independent_reviewer" | "automation";
  covers: string[];
  detail: string;
  verified_at: string;
};

export type ReworkBlocker = {
  blocker_id: string;
  run_id: string;
  problem_id: string;
  task_code: string;
  owner_kind: "problem" | "human" | "environment" | "budget" | "authorization" | "dependency";
  owner_id: string;
  reason: string;
  generation: string;
  active: boolean;
  created_at: string;
};

export type ReverifyAuthorizationScope = {
  problem_id: string;
  run_id: string;
  project_id: string;
  problem_revision: number;
  run_revision: number;
  problem_state: ReworkProblemState;
  latest_execution_id: string;
  plan_hash: string;
  baseline_hashes: Record<string, string>;
  task_codes: string[];
  check_ids: string[];
  profile: string;
  budget_limit: number;
  budget_used: number;
  budget_total: number;
};

export type ReverifyAuthorizationResponse = {
  authorization: {
    authorization_id: string;
    status: string;
    result?: string;
    expires_at: number;
  };
  scope: ReverifyAuthorizationScope;
  results: unknown[];
  detail: ReworkDetailResponse;
  requires_authorization: boolean;
};

export type ReworkListResponse = {
  run_id: string;
  items: ReworkProblem[];
  counts: Record<string, number>;
  blockers: ReworkBlocker[];
  projection_pending: boolean;
};

export type SingleTaskAuthorizationBudget = {
  base_limit: number;
  approved_extra: number;
  policy_limit: number;
  authorization_limit: number | null;
  effective_limit: number;
  used: number;
  remaining: number;
};

export type SingleTaskAuthorization = {
  authorization_id: string;
  status: string;
  operator: string;
  problem_id: string;
  task_code: string;
  purpose: string;
  decision_id: string;
  task_budget_limit: number;
  approval_effective_limit?: number;
  approval_remaining?: number;
  budget?: SingleTaskAuthorizationBudget | null;
  created_at: number;
  expires_at: number;
  execution_id?: string;
  outcome?: string;
  error?: string;
  reason?: string;
};

export type ReworkDetailResponse = {
  problem: ReworkProblem;
  diagnoses: ReworkDiagnosis[];
  decisions: ReworkDecision[];
  executions: ReworkExecution[];
  verifications: ReworkVerification[];
  blockers: ReworkBlocker[];
  single_task_authorizations?: SingleTaskAuthorization[];
};

export type RevisionTaskCard = {
  code: string;
  title: string;
  description: string;
  write_set: string[];
  acceptance: { cmd: string[]; pass_criteria?: string; from_criterion?: string }[];
  [key: string]: unknown;
};

export type ReworkRevisionOptions = {
  cards: Record<string, { expected_card_hash: string; card: RevisionTaskCard; missing_paths?: string[] }>;
  pending_gap_candidates: {
    task_code: string;
    title: string;
    expected_card_hash: string;
    description: string;
    write_set: string[];
    acceptance: RevisionTaskCard["acceptance"];
    missing_paths: string[];
  }[];
};

export type ReworkPreviewResponse = {
  current_revision_source?: boolean;
  problem: ReworkProblem;
  diagnosis: ReworkDiagnosis;
  plan: ReworkRoutePlan;
  impact: ReworkImpact;
  read_only: true;
  generation_request?: { request_id: string; status: "waiting" | "running" | "succeeded" | "failed"; message: string; candidate_id?: string } | null;
  plan_changes?: { task_code: string; title: string; before: string[]; after: string[]; added: string[]; removed: string[]; reason: string; field_changes?: { field: string; before: unknown; after: unknown }[] }[];
  candidate?: { candidate_id: string; status: string; gate_id: string | null; gate_status: string | null; run_revision: number; carryable_credits?: Record<string, number> } | null;
  revision_options?: ReworkRevisionOptions | null;
};

export type ReworkFeedbackEdgeData = {
  id: string;
  problem_id: string;
  source_ref: ReworkArtifactRef;
  target_ref: ReworkArtifactRef;
  state: ReworkProblemState;
  label: string;
};
