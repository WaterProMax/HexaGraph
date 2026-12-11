from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, model_validator

DiscussionSessionStatus = Literal[
    "draft",
    "grouping",
    "round1_independent",
    "cross_review",
    "round_n_revise",
    "converged_pending_human",
    "approved",
    "rejected",
    "budget_exhausted",
    "terminated",
]

DiscussionMode = Literal["standard", "two_bot_advisory"]


class ReviewBallot(BaseModel):
    reviewer_bot_id: str
    proposal_id: str
    scores: dict[str, int]
    score_justification: dict[str, str]
    hard_gate_results: dict[str, bool]
    dissent_items: list[str]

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
    """Scale the default budget with the number of blind proposers/reviewers."""
    n = (
        max(2, participant_count - 1)
        if participant_count >= 3
        else max(2, participant_count)
    )
    max_tokens = (8_000 * n + 3_500 * n * (n - 1)) * max_rounds + 60_000
    wallclock = max(
        300, (60 + 25 * n + 15 * n * (n - 1)) * max_rounds + 120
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