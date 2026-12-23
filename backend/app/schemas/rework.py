"""Contract types for the rework closed loop (RW-01).

The types in this module are the single shared vocabulary for problems,
diagnoses, route plans, impact sets, decisions, executions, blockers and
verification records.  They deliberately use plain string revisions and
baseline hashes instead of storing a second copy of run state: the run snapshot
and SQLite remain the authority.

``schema_version`` is bumped only with a compatible migration; older payloads
must be readable through explicit defaults.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.review_repair import FindingAdjudication

SCHEMA_VERSION = 1

ProblemKind = Literal[
    "implementation_defect",
    "design_gap",
    "design_ambiguity",
    "spec_ambiguity",
    "plan_gap",
    "test_defect",
    "environment_failure",
    "merge_conflict",
    "dependency_wait",
    "discussion_dispute",
    "unknown",
]

ProblemState = Literal[
    "reported",
    "diagnosing",
    "needs_triage",
    "planned",
    "needs_decision",
    "fixing",
    "reverifying",
    "deferred",
    "rejected",
    "resolved",
    "accepted_risk",
]

Route = Literal[
    "discussion_revision",
    "spec_change",
    "design_change",
    "plan_rework",
    "task_repair",
    "test_repair",
    "environment_retry",
    "merge_resolution",
    "wait_dependency",
    "manual_triage",
]

ArtifactKind = Literal["SPEC", "DESIGN", "PLAN", "task", "check", "file", "module", "discussion"]

Severity = Literal["blocker", "major", "minor", "info"]

ActorKind = Literal["human", "bot", "system", "policy"]

DecisionAction = Literal["approve", "reject", "defer", "request_evidence"]

ExecutionStatus = Literal["pending", "running", "succeeded", "failed", "cancelled", "unknown"]

BlockerOwnerKind = Literal["problem", "human", "environment", "budget", "authorization", "dependency"]

VerificationResult = Literal["passed", "failed", "skipped", "unknown"]

VerificationReviewerKind = Literal["human", "bot", "independent_reviewer", "automation"]


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class ArtifactRef(BaseModel):
    """A stable, versioned reference to a document/task/check/file entry."""

    kind: ArtifactKind
    id: str
    version: str = ""
    content_hash: str = ""

    @model_validator(mode="after")
    def _require_id(self) -> "ArtifactRef":
        if not self.id.strip():
            raise ValueError("artifact ref id must not be empty")
        return self


class ProblemRecord(BaseModel):
    problem_id: str
    run_id: str
    project_id: str = ""
    kind: ProblemKind = "unknown"
    workflow_state: ProblemState = "reported"
    severity: Severity = "major"
    title: str = ""
    detail: str = ""
    source_refs: list[ArtifactRef] = Field(default_factory=list)
    source_attempt: str = ""
    baseline_hashes: dict[str, str] = Field(default_factory=dict)
    observed_commit: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    signature: str = ""
    revision: int = 1
    schema_version: int = SCHEMA_VERSION
    task_code: str | None = None
    module_id: str = ""
    related_requirement_id: str | None = None
    legacy_unbound: bool = False
    latest_diagnosis_id: str = ""
    latest_decision_id: str = ""
    latest_execution_id: str = ""
    route_plan: dict[str, Any] | None = None
    created_at: str = Field(default_factory=_utcnow)
    updated_at: str = Field(default_factory=_utcnow)


class DiagnosisRecord(BaseModel):
    diagnosis_id: str = ""
    problem_id: str = ""
    candidate_kind: ProblemKind = "unknown"
    violations: list[str] = Field(default_factory=list)
    target_candidates: list[ArtifactRef] = Field(default_factory=list)
    facts: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    suggested_route: Route | None = None
    model_ref: str = ""
    bot_id: str = ""
    policy_version: str = "1"
    created_at: str = Field(default_factory=_utcnow)

    @property
    def evidence_complete(self) -> bool:
        return bool(self.facts) and not self.unknowns


class RoutePlan(BaseModel):
    rule_id: str
    route: Route
    target_refs: list[ArtifactRef] = Field(default_factory=list)
    owner_role: str = ""
    impact: "ImpactSet" = Field(default_factory=lambda: ImpactSet())
    required_approvals: list[str] = Field(default_factory=list)
    resume_checks: list[ArtifactRef] = Field(default_factory=list)
    reason: str = ""
    input_revision: int = 0
    baseline_hashes: dict[str, str] = Field(default_factory=dict)
    policy_version: str = "1"
    auto_executable: bool = False
    rule_hits: list[str] = Field(default_factory=list)


class ImpactSet(BaseModel):
    redo: list[str] = Field(default_factory=list)
    reverify: list[str] = Field(default_factory=list)
    wait: list[str] = Field(default_factory=list)
    unaffected: list[str] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)
    reasons: dict[str, str] = Field(default_factory=dict)
    paths: list[dict[str, Any]] = Field(default_factory=list)
    target_refs: list[ArtifactRef] = Field(default_factory=list)

    def all_codes(self) -> list[str]:
        return sorted(set(self.redo) | set(self.reverify) | set(self.wait) | set(self.unaffected) | set(self.unknown))


class ReworkDecision(BaseModel):
    decision_id: str = ""
    problem_id: str = ""
    route: Route = "manual_triage"
    target_refs: list[ArtifactRef] = Field(default_factory=list)
    actor: str = ""
    actor_kind: ActorKind = "human"
    reason: str = ""
    decision: DecisionAction = "approve"
    expected_revision: int = 0
    approvals: list[str] = Field(default_factory=list)
    candidate_id: str = ""
    revision: int = 0
    finding_adjudications: list[FindingAdjudication] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utcnow)


class ReworkExecution(BaseModel):
    execution_id: str = ""
    problem_id: str = ""
    decision_id: str = ""
    repair_task_codes: list[str] = Field(default_factory=list)
    attempt_ids: list[str] = Field(default_factory=list)
    candidate_id: str = ""
    generation: str = ""
    round: int = 1
    status: ExecutionStatus = "pending"
    error: str = ""
    created_at: str = Field(default_factory=_utcnow)
    updated_at: str = Field(default_factory=_utcnow)


class TaskBlocker(BaseModel):
    blocker_id: str = ""
    run_id: str = ""
    problem_id: str = ""
    task_code: str = ""
    owner_kind: BlockerOwnerKind = "problem"
    owner_id: str = ""
    reason: str = ""
    generation: str = ""
    active: bool = True
    created_at: str = Field(default_factory=_utcnow)


class VerificationRecord(BaseModel):
    verification_id: str = ""
    problem_id: str = ""
    rework_id: str = ""
    check_id: str = ""
    task_code: str = ""
    attempt_id: str = ""
    baseline_hashes: dict[str, str] = Field(default_factory=dict)
    input_fingerprint: str = ""
    integration_sha: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    result: VerificationResult = "unknown"
    reviewer: str = ""
    reviewer_kind: VerificationReviewerKind = "human"
    covers: list[str] = Field(default_factory=list)
    detail: str = ""
    verified_at: str = Field(default_factory=_utcnow)


class CommandReceipt(BaseModel):
    receipt_id: str = ""
    run_id: str = ""
    command_id: str = ""
    idempotency_key: str = ""
    request_hash: str = ""
    expected_revision: int = 0
    status: str = "completed"
    result: dict[str, Any] = Field(default_factory=dict)
    active_execution_id: str = ""
    created_at: str = Field(default_factory=_utcnow)


class ProblemCreate(BaseModel):
    kind: ProblemKind = "unknown"
    title: str = ""
    detail: str = ""
    severity: Severity = "major"
    task_code: str | None = None
    module_id: str = ""
    source_refs: list[ArtifactRef] = Field(default_factory=list)
    source_attempt: str = ""
    baseline_hashes: dict[str, str] = Field(default_factory=dict)
    observed_commit: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    signature: str = ""
    related_requirement_id: str | None = None

    @model_validator(mode="after")
    def _require_evidence_or_detail(self) -> "ProblemCreate":
        if not self.detail.strip() and not self.evidence_refs and not self.source_refs:
            raise ValueError("a problem requires detail, evidence_refs or source_refs")
        return self


class DiagnosisSubmit(BaseModel):
    candidate_kind: ProblemKind = "unknown"
    violations: list[str] = Field(default_factory=list)
    target_candidates: list[ArtifactRef] = Field(default_factory=list)
    facts: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    suggested_route: Route | None = None
    model_ref: str = ""
    bot_id: str = ""
    policy_version: str = "1"


class DecisionSubmit(BaseModel):
    decision: DecisionAction = "approve"
    route: Route | None = None
    target_refs: list[ArtifactRef] = Field(default_factory=list)
    reason: str = ""
    expected_revision: int = 0
    candidate_id: str = ""
    task_revision_patches: list[dict[str, Any]] | None = None
    selected_gap_tasks: list[str] = Field(default_factory=list)
    finding_adjudications: list[FindingAdjudication] = Field(default_factory=list)


class ExecuteSubmit(BaseModel):
    expected_revision: int = 0
    idempotency_key: str = ""
    decision_id: str = ""


class ReverifySubmit(BaseModel):
    task_code: str
    reason: str = ""


class ExecutionReconcileSubmit(BaseModel):
    decision: Literal["mark_failed", "mark_succeeded"] = "mark_failed"
    reason: str = ""
    expected_revision: int = 0


class VerificationSubmit(BaseModel):
    check_id: str = ""
    task_code: str = ""
    attempt_id: str = ""
    baseline_hashes: dict[str, str] = Field(default_factory=dict)
    input_fingerprint: str = ""
    integration_sha: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    result: VerificationResult = "unknown"
    reviewer: str = ""
    reviewer_kind: VerificationReviewerKind = "human"
    covers: list[str] = Field(default_factory=list)
    detail: str = ""


class ReverifyAuthorizationSubmit(BaseModel):
    """Explicit human confirmation for one problem-scoped reverify check."""

    confirm_reverify: bool = False
    expected_revision: int = 0
    plan_hash: str = ""
    problem_id: str = ""
    task_codes: list[str] = Field(default_factory=list)
    check_ids: list[str] = Field(default_factory=list)
    budget_limit: int | None = None
    reason: str = ""


class SingleTaskAuthorizationSubmit(BaseModel):
    """Explicit owner approval for one bounded task-repair execution."""

    confirm_single_task_execution: bool = False
    expected_revision: int = 0
    plan_hash: str = ""
    problem_id: str = ""
    task_code: str = ""
    purpose: str = "task_repair"
    task_budget_limit: int = 0
    expires_seconds: int = 900
    reason: str = ""


class SingleTaskExecutionSubmit(BaseModel):
    expected_revision: int = 0
    idempotency_key: str = ""
    authorization_id: str = ""


class SingleTaskRevokeSubmit(BaseModel):
    expected_revision: int = 0
    reason: str = ""


class RoutePreviewRequest(BaseModel):
    route: Route | None = None
    target_refs: list[ArtifactRef] = Field(default_factory=list)


RoutePlan.model_rebuild()

__all__ = [
    "ActorKind",
    "ArtifactKind",
    "ArtifactRef",
    "BlockerOwnerKind",
    "CommandReceipt",
    "DecisionAction",
    "DecisionSubmit",
    "DiagnosisRecord",
    "DiagnosisSubmit",
    "ExecuteSubmit",
    "ExecutionReconcileSubmit",
    "ReverifyAuthorizationSubmit",
    "ReverifySubmit",
    "ExecutionStatus",
    "ImpactSet",
    "ProblemCreate",
    "ProblemKind",
    "ProblemRecord",
    "ProblemState",
    "Route",
    "RoutePlan",
    "RoutePreviewRequest",
    "SingleTaskAuthorizationSubmit",
    "SingleTaskExecutionSubmit",
    "SingleTaskRevokeSubmit",
    "ReworkDecision",
    "ReworkExecution",
    "SCHEMA_VERSION",
    "Severity",
    "TaskBlocker",
    "VerificationRecord",
    "VerificationResult",
    "VerificationSubmit",
]