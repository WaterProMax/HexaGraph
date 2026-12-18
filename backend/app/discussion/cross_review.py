"""Cross review for P4 discussions: no self review.

Ballot scores never decide a proposal on their own; they are only summarised
per proposal so convergence can compare the spread against a threshold.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.discussion.models import (
    DiscussionGenerationToken,
    DiscussionSession,
    ReviewBallot,
)
from app.discussion.proposals import open_cross_review as _open_cross_review
from app.discussion.requirement_scope import (
    assert_scope_adopted,
    validate_condition_results,
)
from app.discussion.session_store import (
    DiscussionSessionStore,
    InvalidStatus,
    NotParticipant,
    assert_generation_current,
    retry_locked,
)
from app.storage.models import DiscussionProposalRow, DiscussionReviewRow

REVIEW_DIMENSIONS = ("value", "feasibility", "testability", "clarity")


class ProposalNotFound(Exception):
    pass


class SelfReviewForbidden(Exception):
    pass


class DuplicateReview(Exception):
    pass


async def _submit_once(
    session: AsyncSession,
    session_id: str,
    ballot: ReviewBallot,
    generation: DiscussionGenerationToken | None = None,
) -> dict:
    store = DiscussionSessionStore(session)
    record = await store.get_locked(session_id)
    if generation is not None:
        # Stale ballots never land in a newer round/epoch or a stopped session.
        assert_generation_current(record, generation)
    if record.status != "cross_review":
        raise InvalidStatus(record.status)
    try:
        assert_scope_adopted(record)
    except ValueError as exc:
        raise InvalidStatus(str(exc)) from exc
    proposers = record.proposer_bot_ids or record.participant_bot_ids
    if ballot.reviewer_bot_id not in proposers:
        raise NotParticipant(ballot.reviewer_bot_id)
    proposal = await session.get(DiscussionProposalRow, ballot.proposal_id)
    if proposal is None or proposal.session_id != session_id:
        raise ProposalNotFound(ballot.proposal_id)
    if proposal.round != record.current_round:
        raise ProposalNotFound("proposal is not in the current round")
    try:
        validate_condition_results(ballot, record, proposal_body=proposal.body_md)
    except ValueError as exc:
        raise InvalidStatus(str(exc)) from exc
    if (proposal.payload or {}).get("stale"):
        raise ProposalNotFound(ballot.proposal_id)
    if ballot.reviewer_bot_id == proposal.author_bot_id:
        raise SelfReviewForbidden(ballot.proposal_id)
    existing = await session.execute(
        select(DiscussionReviewRow).where(
            DiscussionReviewRow.session_id == session_id,
            DiscussionReviewRow.reviewer_bot_id == ballot.reviewer_bot_id,
            DiscussionReviewRow.proposal_id == ballot.proposal_id,
        )
    )
    if existing.scalars().first() is not None:
        raise DuplicateReview(ballot.proposal_id)
    review_id = str(uuid.uuid4())
    session.add(
        DiscussionReviewRow(
            review_id=review_id,
            session_id=session_id,
            reviewer_bot_id=ballot.reviewer_bot_id,
            proposal_id=ballot.proposal_id,
            payload=ballot.model_dump(),
        )
    )
    try:
        await session.flush()
    except IntegrityError as exc:
        raise DuplicateReview(ballot.proposal_id) from exc
    return {
        "review_id": review_id,
        "session_id": session_id,
        "reviewer_bot_id": ballot.reviewer_bot_id,
        "proposal_id": ballot.proposal_id,
        "scores": ballot.scores,
        "score_justification": ballot.score_justification,
        "hard_gate_results": ballot.hard_gate_results,
        "dissent_items": ballot.dissent_items,
        "boundary_version": ballot.boundary_version,
        "condition_results": [item.model_dump() for item in ballot.condition_results],
        "boundary_challenges": [item.model_dump() for item in ballot.boundary_challenges],
    }


async def submit_review(
    session_id: str,
    ballot: ReviewBallot,
    *,
    session: AsyncSession,
    generation: DiscussionGenerationToken | None = None,
) -> dict:
    return await retry_locked(
        session,
        lambda: _submit_once(session, session_id, ballot, generation=generation),
    )


def score_spread(ballots: list[ReviewBallot]) -> float:
    """Statistics only; never used by submit_review or convergence decisions."""
    if not ballots:
        return 0.0
    totals = [sum(ballot.scores.values()) for ballot in ballots]
    return float(max(totals) - min(totals))


def proposal_totals(ballots: list[ReviewBallot]) -> dict[str, float]:
    """Average total score per proposal; proposals without ballots are omitted."""
    sums: dict[str, float] = {}
    counts: dict[str, int] = {}
    for ballot in ballots:
        total = float(sum(ballot.scores.values()))
        sums[ballot.proposal_id] = sums.get(ballot.proposal_id, 0.0) + total
        counts[ballot.proposal_id] = counts.get(ballot.proposal_id, 0) + 1
    return {
        proposal_id: sums[proposal_id] / counts[proposal_id] for proposal_id in sums
    }


def proposal_spread(
    ballots: list[ReviewBallot], proposal_ids: list[str] | None = None
) -> float | None:
    """Max minus min average total across scored proposals.

    Fewer than two scored proposals is a single-proposal round, whose spread is
    defined as 0.0 (not undefined).  Zero scored proposals returns None.
    """
    if proposal_ids is None:
        totals = proposal_totals(ballots)
    else:
        wanted = set(proposal_ids)
        totals = proposal_totals(
            [ballot for ballot in ballots if ballot.proposal_id in wanted]
        )
    if not totals:
        return None
    values = list(totals.values())
    return float(max(values) - min(values))


def dimension_spreads(
    ballots: list[ReviewBallot], proposal_ids: list[str] | None = None
) -> dict[str, float]:
    """Per-dimension max-minus-min average across scored proposals."""
    wanted = set(proposal_ids) if proposal_ids is not None else None
    selected = [
        ballot
        for ballot in ballots
        if wanted is None or ballot.proposal_id in wanted
    ]
    proposal_ids_scored = {ballot.proposal_id for ballot in selected}
    if not proposal_ids_scored:
        return {dimension: 0.0 for dimension in REVIEW_DIMENSIONS}
    spreads: dict[str, float] = {}
    for dimension in REVIEW_DIMENSIONS:
        averages: list[float] = []
        for proposal_id in proposal_ids_scored:
            scores = [
                float(ballot.scores[dimension])
                for ballot in selected
                if ballot.proposal_id == proposal_id
                and dimension in ballot.scores
            ]
            if scores:
                averages.append(sum(scores) / len(scores))
        spreads[dimension] = (
            float(max(averages) - min(averages)) if averages else 0.0
        )
    return spreads


@dataclass(frozen=True)
class EffectiveDimensionScores:
    scores: dict[str, float]
    fallback_dimensions: list[str]
    min_single_dimension_score: float | None
    max_dimension_score: float | None


def effective_dimension_scores(
    ballots: list[ReviewBallot],
    reviewer_primary_dims: dict[str, str],
    proposal_ids: list[str] | None = None,
) -> EffectiveDimensionScores:
    """Dimension averages with primary-reviewer weighting and mean fallback.

    Reviewers whose ``primary_dimension`` matches a dimension are averaged
    within that dimension first, so two backend reviewers cannot double-weight
    feasibility.  Dimensions with no primary reviewer fall back to the mean of
    every reviewer and are flagged, not silently treated as zero.
    """
    wanted = set(proposal_ids) if proposal_ids is not None else None
    selected = [
        ballot
        for ballot in ballots
        if wanted is None or ballot.proposal_id in wanted
    ]
    scores: dict[str, float] = {}
    fallbacks: list[str] = []
    for dimension in REVIEW_DIMENSIONS:
        primary_scores = [
            float(ballot.scores[dimension])
            for ballot in selected
            if dimension in ballot.scores
            and reviewer_primary_dims.get(ballot.reviewer_bot_id) == dimension
        ]
        if primary_scores:
            scores[dimension] = sum(primary_scores) / len(primary_scores)
            continue
        all_scores = [
            float(ballot.scores[dimension])
            for ballot in selected
            if dimension in ballot.scores
        ]
        fallbacks.append(dimension)
        scores[dimension] = (
            sum(all_scores) / len(all_scores) if all_scores else 0.0
        )
    all_single_scores = [
        float(score)
        for ballot in selected
        for score in ballot.scores.values()
    ]
    return EffectiveDimensionScores(
        scores=scores,
        fallback_dimensions=fallbacks,
        min_single_dimension_score=(
            min(all_single_scores) if all_single_scores else None
        ),
        max_dimension_score=max(scores.values()) if scores else None,
    )


async def open_cross_review(
    session_id: str, *, session: AsyncSession
) -> DiscussionSession:
    return await _open_cross_review(session_id, session=session)


__all__ = [
    "DuplicateReview",
    "EffectiveDimensionScores",
    "ProposalNotFound",
    "SelfReviewForbidden",
    "dimension_spreads",
    "effective_dimension_scores",
    "open_cross_review",
    "proposal_spread",
    "proposal_totals",
    "score_spread",
    "submit_review",
]