from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DiscussionSessionStatus = Literal[
    "draft",
    "grouping",
    "round1_independent",
    "cross_review",
    "awaiting_scope_decision",
    "round_n_revise",
    "converged_pending_human",
    "approved",
    "rejected",
    "budget_exhausted",
    "terminated",
]

DiscussionMode = Literal["standard", "two_bot_advisory"]


class ScopeSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_type: str
    source_id: str
    excerpt: str = ""
    document_id: str | None = None


class ScopeHistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int
    change: str
    text: str
    disposition: str = "open"
    blocking: bool = True
    actor: str = "requirement_clarifier"


class ScopeResolution(BaseModel):
    """Verifiable user answer for a pending scope question.

    ``source`` must quote a persisted user input verbatim.  The program checks
    that the quote exists and that it addresses every part of the question;
    the model's own "已确认" wording is not evidence.
    """

    model_config = ConfigDict(extra="forbid")
    question_item_id: str
    source: ScopeSource
    resolved_content: str
    answer_status: Literal["complete", "partial"] = "complete"
    remaining_question: str = ""
    resolved_in_version: int | None = None


class RequirementScopeItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str
    kind: str
    text: str
    source: ScopeSource
    blocking: bool = True
    blocking_reason: str = ""
    disposition: str = "open"
    resolution: ScopeResolution | None = None
    resolves_question_ids: list[str] = []
    replaces_item_id: str | None = None
    history: list[ScopeHistoryEntry] = []

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        value = value.strip().upper()
        if value not in {"R", "X", "A", "Q"}:
            raise ValueError("requirement scope kind must be R, X, A or Q")
        return value

    @field_validator("item_id", "text")
    @classmethod
    def _present(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("scope item id and text are required")
        return value.strip()


class CompletionCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    condition_id: str
    item_id: str
    question: str
    evidence_types: list[str] = []
    minimum_required: bool = False
    blocking: bool = True
    stage: str = "round"


class ScopeSupplement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supplement_id: str
    text: str
    created_at: str
    actor: str
    used_in_version: int | None = None


class ScopeChangeSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    added: list[str] = []
    removed: list[str] = []
    changed: list[str] = []
    unresolved: list[str] = []


class RequirementScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = 0
    status: str = "pending"
    original_requirement: str
    original_message_id: str = "original"
    items: list[RequirementScopeItem] = []
    conditions: list[CompletionCondition] = []
    supplements: list[ScopeSupplement] = []
    parent_version: int | None = None
    change_summary: ScopeChangeSummary = ScopeChangeSummary()
    prompt_version: int = 1
    created_by: str = "requirement_clarifier"
    created_at: str = ""
    adopted_at: str | None = None
    adopted_by: str | None = None
    error: str | None = None
    generation: int = 0


class ConditionEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_kind: str = "proposal"
    artifact_id: str
    section: str = ""
    excerpt: str = ""


class ConditionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    condition_id: str
    verdict: str
    evidence: list[ConditionEvidence] = []
    rationale: str = ""

    @field_validator("verdict")
    @classmethod
    def _verdict(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"pass", "fail", "insufficient", "user_decision"}:
            raise ValueError("unknown completion condition verdict")
        return value


class BoundaryChallenge(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str
    challenge: str
    severity: str = "blocking"
    requires_user: bool = False
    # A reviewer may reopen an already-answered question only with concrete
    # new evidence (for example a newer user supplement that conflicts).
    evidence: str = ""

    @field_validator("severity")
    @classmethod
    def _severity(cls, value: str) -> str:
        value = value.strip().lower().replace("-", "_")
        if value in {"none", "nonblocking", "non_blocking", "low", "minor", "info", "medium", "moderate"}:
            return "non_blocking"
        if value in {"blocking", "blocker", "block", "high", "critical", "major"}:
            return "blocking"
        raise ValueError("boundary challenge severity must be blocking or non_blocking")


class ReviewBallot(BaseModel):
    reviewer_bot_id: str
    proposal_id: str
    scores: dict[str, int]
    score_justification: dict[str, str]
    hard_gate_results: dict[str, bool]
    dissent_items: list[str]
    boundary_version: int | None = None
    condition_results: list[ConditionResult] = Field(default_factory=list)
    boundary_challenges: list[BoundaryChallenge] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_ballot(self) -> "ReviewBallot":
        if not self.scores:
            raise ValueError("scores must not be empty")
        if set(self.scores) != set(self.score_justification):
            raise ValueError("score_justification keys must match scores")
        required = {"coverage", "conflicts_closed_or_recorded", "evidence_complete"}
        if not required <= set(self.hard_gate_results):
            raise ValueError("hard_gate_results is missing a required gate")
        return self


class DecisionPackage(BaseModel):
    decision_id: str
    session_id: str
    requirement_snapshot_hash: str
    proposal_ids: list[str]
    dissent_items: list[str]
    hard_gate_summary: dict[str, bool]
    body_md: str
    sha256: str


class DecisionRevision(BaseModel):
    revision: int
    package: DecisionPackage
    status: Literal[
        "pending", "approved", "changes_requested", "rejected", "superseded"
    ] = "pending"
    comment: str | None = None
    created_at: str = ""
    resolved_at: str | None = None
    lint_report: dict | None = None
    post_review_summary: list[dict] = Field(default_factory=list)


class DiscussionBudget(BaseModel):
    max_rounds: int = 3
    max_tokens: int | None = None
    max_wallclock_seconds: int | None = None
    # ``None`` keeps the pre-threshold behaviour (hard gates only). New sessions
    # get the 10% default written by the create route.
    score_gap_threshold: float | None = None


def default_budget_for(
    participant_count: int, *, max_rounds: int = 3
) -> DiscussionBudget:
    """Scale the default budget with the number of blind proposers/reviewers.

    Protocol 2 adds a clarification phase and one evidence-backed review result
    per completion condition.  A real three-bot session with a 31-condition
    boundary spent about 50k tokens clarifying and about 55k per proposal +
    review round.  The old defaults only covered the score-only protocol and
    stopped such a session in the middle of round two.  This is deliberately a
    larger safety cap, not an unlimited budget: a session that reaches it is
    handed to the human with an explicitly unfinished report.
    """
    n = (
        max(2, participant_count - 1)
        if participant_count >= 3
        else max(2, participant_count)
    )
    max_tokens = (24_000 * n + 10_000 * n * (n - 1)) * max_rounds + 90_000
    wallclock = max(
        600, (90 + 35 * n + 20 * n * (n - 1)) * max_rounds + 180
    )
    return DiscussionBudget(
        max_rounds=max_rounds,
        max_tokens=max_tokens,
        max_wallclock_seconds=wallclock,
        score_gap_threshold=2.0,
    )


def _normalize_dissent_text(text: object) -> str:
    return " ".join(str(text or "").split()).strip()


class DiscussionSession(BaseModel):
    session_id: str
    project_id: str
    leader_bot_id: str
    participant_bot_ids: list[str]
    status: DiscussionSessionStatus
    current_round: int
    budget: DiscussionBudget
    requirement_snapshot_hash: str
    decision_package: DecisionPackage | None = None
    # Append-only delivery history: request_changes never erases an old body or
    # sha256, and a new synthesis writes revision + 1.
    decision_revisions: list[DecisionRevision] = Field(default_factory=list)
    human_round_extensions: list[dict] = Field(default_factory=list)
    tokens_by_phase: dict[str, int] = Field(default_factory=dict)
    # Grouping decides who writes/reviews.  ``standard`` keeps the Leader out
    # of blind proposals and ballots; ``two_bot_advisory`` lets both bots write
    # and review once, then always hands the result to a human.
    discussion_mode: DiscussionMode = "standard"
    proposer_bot_ids: list[str] = Field(default_factory=list)
    requirement_text: str = ""
    previous_session_id: str | None = None
    resolution_comment: str | None = None
    paused: bool = False
    tokens_used: int = 0
    elapsed_seconds: int = 0
    created_at: str = ""
    # Cooperative control state.  Every field has a default so payloads written
    # before this change still validate when a session row is loaded.
    control_revision: int = 0
    pause_requested: bool = False
    control_epoch: int = 0
    checkpoint: dict = Field(default_factory=dict)
    interventions: list[dict] = Field(default_factory=list)
    round_end_reason: dict | None = None
    # One entry per independent reviewer for the latest post-synthesis review.
    post_review_summary: list[dict] = Field(default_factory=list)
    # Frozen at grouping time: role/default dimension/model/provider plus prompt
    # versions and hashes, so later bot edits cannot drift a live discussion.
    execution_snapshot: dict = Field(default_factory=dict)
    # Conductor steering: every accepted user supplement bumps the revision so
    # in-flight model calls captured before it can be marked stale.
    conductor_revision: int = 0
    steers: list[dict] = Field(default_factory=list)
    # Protocol 1 keeps historical score-only sessions readable. Protocol 2
    # persists scope drafts and adopted versions in the existing session JSON.
    protocol_version: int = 1
    # Leader planning pipeline version.  Sessions written before this field
    # existed load as legacy version 1; new sessions can opt into v2.
    planning_version: int = 1
    # Empty keeps the integer planning_version. "2.1" is an explicit opt-in
    # and is never applied to an existing frozen v2 session.
    planning_protocol: str = ""
    planning_product_reviewer_bot_id: str = ""
    planning_technical_reviewer_bot_id: str = ""
    # Optional read-only repository analysis authorization for existing projects.
    repository_analysis_authorization: dict = Field(default_factory=dict)
    requirement_scope: RequirementScope | None = None
    scope_versions: list[RequirementScope] = Field(default_factory=list)
    adopted_scope_version: int | None = None
    scope_adoptions: list[dict] = Field(default_factory=list)
    requirement_report: dict | None = None
    final_requirement_report: dict | None = None
    # Calls whose provider response omitted usage are never counted as known
    # zero-cost calls.  Each entry records the operation and phase only.
    usage_unknown: list[dict] = Field(default_factory=list)

    def resolved_dissent_items(self) -> list[str]:
        """Dissent items the user explicitly answered through the wizard."""
        items: list[str] = []
        seen: set[str] = set()
        for steer in self.steers:
            if not isinstance(steer, dict):
                continue
            for raw in steer.get("resolved_dissent_items") or []:
                text = str(raw or "").strip()
                key = _normalize_dissent_text(text)
                if not key or key in seen:
                    continue
                seen.add(key)
                items.append(text)
        return items

    def resolved_dissent_keys(self) -> set[str]:
        return {_normalize_dissent_text(item) for item in self.resolved_dissent_items()}

    def is_dissent_resolved(self, text: object) -> bool:
        key = _normalize_dissent_text(text)
        return bool(key) and key in self.resolved_dissent_keys()

    def effective_max_rounds(self) -> int:
        return int(self.budget.max_rounds) + len(self.human_round_extensions)


@dataclass
class DiscussionRoundState:
    current_round: int
    budget: DiscussionBudget
    tokens_used: int
    elapsed_seconds: int
    hard_gate_pass_counts: list[int]
    dissent_items: list[str]
    all_required_hard_gates_pass: bool
    score_spread: float | None = None
    discussion_mode: str = "standard"
    expected_reviews: int = 0
    received_reviews: int = 0
    absent_bot_ids: list[str] = field(default_factory=list)
    review_quorum_met: bool = True
    max_dimension_spread: float | None = None
    dimension_spreads: dict[str, float] = field(default_factory=dict)
    dimension_scores: dict[str, float] = field(default_factory=dict)
    fallback_dimensions: list[str] = field(default_factory=list)
    min_single_dimension_score: float | None = None
    requirement_report: dict | None = None


@dataclass(frozen=True)
class DiscussionGenerationToken:
    """Identity of the work generation a model call was started for.

    Created from the same ``DiscussionSession`` snapshot that built the prompt,
    before the model call, and threaded through retries and the persist
    transaction.  A write whose token no longer matches the locked session (new
    round, new control epoch, paused/pause-requested/manual-ended/terminal) is a
    stale generation and must be discarded instead of re-signed with the live
    epoch.
    """

    session_id: str
    round_no: int
    control_epoch: int
    operation: str
    work_key: str


__all__ = [
    "DecisionPackage",
    "DecisionRevision",
    "DiscussionBudget",
    "DiscussionGenerationToken",
    "DiscussionMode",
    "DiscussionRoundState",
    "DiscussionSession",
    "DiscussionSessionStatus",
    "ReviewBallot",
    "default_budget_for",
]