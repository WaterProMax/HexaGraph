"""Deterministic convergence decision for a P4 discussion round.

The decision uses hard-gate booleans, the per-proposal score spread, dissent
records, round counts and budget usage.  It is a pure function of
``DiscussionRoundState``; ballots never pick a winner, the spread only has to
fall within ``DiscussionBudget.score_gap_threshold``.
"""

from __future__ import annotations

import math

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.discussion.cross_review import (
    REVIEW_DIMENSIONS,
    dimension_spreads,
    effective_dimension_scores,
    proposal_spread,
)
from app.discussion.models import (
    DiscussionRoundState,
    DiscussionSession,
    ReviewBallot,
)
from app.discussion.requirement_scope import build_requirement_report, is_bounded
from app.storage.models import DiscussionProposalRow, DiscussionReviewRow

REQUIRED_HARD_GATES = ("coverage", "conflicts_closed_or_recorded", "evidence_complete")
REQUIRED_HARD_GATE_COUNT = len(REQUIRED_HARD_GATES)


def _gate_summary(
    reviews_by_proposal: dict[str, list[ReviewBallot]],
    *,
    review_quorum_met: bool = True,
) -> dict[str, bool]:
    if (
        not review_quorum_met
        or not reviews_by_proposal
        or any(not reviews for reviews in reviews_by_proposal.values())
    ):
        return {gate: False for gate in REQUIRED_HARD_GATES}
    all_reviews = [
        review for reviews in reviews_by_proposal.values() for review in reviews
    ]
    return {
        gate: all(review.hard_gate_results.get(gate, False) for review in all_reviews)
        for gate in REQUIRED_HARD_GATES
    }


def _proposer_ids(record: DiscussionSession) -> list[str]:
    return list(record.proposer_bot_ids or record.participant_bot_ids)


def _review_quorum(
    record: DiscussionSession,
    proposals: list[DiscussionProposalRow],
    reviews_by_proposal: dict[str, list[ReviewBallot]],
) -> tuple[int, int, bool]:
    """Expected/received ballots and whether the round meets quorum.

    Quorum requires every live proposal to receive at least one non-self
    ballot and the total received ballots to cover at least two thirds of the
    expected reviews.  A missing reviewer therefore still counts in the
    denominator (3 proposers × 2 = 6 expected; 4 received is 66.7% and passes).
    """
    live = [
        proposal
        for proposal in proposals
        if not (proposal.payload or {}).get("stale")
    ]
    if not live:
        return 0, 0, False
    expected_per_proposal = max(0, len(_proposer_ids(record)) - 1)
    expected = expected_per_proposal * len(live)
    live_ids = {proposal.proposal_id for proposal in live}
    received = sum(
        1
        for proposal_id, ballots in reviews_by_proposal.items()
        if proposal_id in live_ids
        for _ballot in ballots
    )
    every_proposal_has_one = all(
        len(reviews_by_proposal.get(proposal.proposal_id, [])) >= 1
        for proposal in live
    )
    threshold = math.ceil(expected * 2 / 3) if expected else 0
    return expected, received, every_proposal_has_one and received >= threshold


async def _round_proposals_reviews(
    session: AsyncSession, session_id: str, round_no: int
) -> tuple[list[DiscussionProposalRow], dict[str, list[ReviewBallot]]]:
    proposals = [
        proposal
        for proposal in (
            await session.execute(
                select(DiscussionProposalRow)
                .where(
                    DiscussionProposalRow.session_id == session_id,
                    DiscussionProposalRow.round == round_no,
                )
                .order_by(DiscussionProposalRow.proposal_id)
            )
        ).scalars()
        if not (proposal.payload or {}).get("stale")
    ]
    proposal_ids = [proposal.proposal_id for proposal in proposals]
    reviews: dict[str, list[ReviewBallot]] = {
        proposal_id: [] for proposal_id in proposal_ids
    }
    if proposal_ids:
        rows = list(
            (
                await session.execute(
                    select(DiscussionReviewRow)
                    .where(
                        DiscussionReviewRow.session_id == session_id,
                        DiscussionReviewRow.proposal_id.in_(proposal_ids),
                    )
                    .order_by(
                        DiscussionReviewRow.proposal_id,
                        DiscussionReviewRow.reviewer_bot_id,
                    )
                )
            ).scalars()
        )
        for row in rows:
            reviews.setdefault(row.proposal_id, []).append(
                ReviewBallot.model_validate(row.payload)
            )
    return proposals, reviews


async def current_round_gate_summary(
    session: AsyncSession, record: DiscussionSession
) -> dict[str, bool]:
    proposals, reviews = await _round_proposals_reviews(
        session, record.session_id, record.current_round
    )
    _expected, _received, quorum_met = _review_quorum(record, proposals, reviews)
    return _gate_summary(reviews, review_quorum_met=quorum_met)


async def build_round_state(
    session: AsyncSession,
    record: DiscussionSession,
    *,
    tokens_used: int = 0,
    elapsed_seconds: int = 0,
    extra_dissent: list[str] | None = None,
) -> DiscussionRoundState:
    counts: list[int] = []
    spread: float | None = None
    expected_reviews = 0
    received_reviews = 0
    review_quorum_met = True
    absent_bot_ids: list[str] = []
    current_dissent: list[str] = []
    max_dimension_spread: float | None = None
    dimension_spread_values: dict[str, float] = {}
    dimension_scores: dict[str, float] = {}
    fallback_dimensions: list[str] = []
    min_single_dimension_score: float | None = None
    requirement_report: dict | None = None
    checkpoint = record.checkpoint or {}
    snapshot_participants = (record.execution_snapshot or {}).get("participants") or {}
    primary_dims = {
        bot_id: str(data.get("primary_dimension") or "")
        for bot_id, data in snapshot_participants.items()
        if isinstance(data, dict)
    }
    for round_no in range(1, record.current_round + 1):
        proposals, reviews = await _round_proposals_reviews(
            session, record.session_id, round_no
        )
        expected, received, quorum_met = _review_quorum(record, proposals, reviews)
        summary = _gate_summary(reviews, review_quorum_met=quorum_met)
        counts.append(sum(summary.values()) if proposals else 0)
        if round_no == record.current_round:
            ballots = [
                ballot for ballots in reviews.values() for ballot in ballots
            ]
            # Dissent is round-scoped: an issue raised in round 1 and actually
            # fixed in round 2 must not keep blocking convergence (or the
            # Leader Linter) forever.  Only the current round's ballots plus
            # explicit caller-provided items count.
            current_dissent = [
                item for ballot in ballots for item in ballot.dissent_items
            ]
            proposal_ids = [proposal.proposal_id for proposal in proposals]
            spread = proposal_spread(ballots, proposal_ids)
            if ballots and all(
                set(REVIEW_DIMENSIONS) <= set(ballot.scores)
                for ballot in ballots
            ):
                dimension_spread_values = dimension_spreads(
                    ballots, proposal_ids
                )
                max_dimension_spread = (
                    max(dimension_spread_values.values())
                    if dimension_spread_values
                    else None
                )
                effective = effective_dimension_scores(
                    ballots, primary_dims, proposal_ids
                )
                dimension_scores = effective.scores
                fallback_dimensions = effective.fallback_dimensions
                min_single_dimension_score = effective.min_single_dimension_score
            else:
                dimension_spread_values = {}
                max_dimension_spread = None
                dimension_scores = {}
                fallback_dimensions = []
                min_single_dimension_score = None
            expected_reviews = expected
            received_reviews = received
            review_quorum_met = quorum_met
            if is_bounded(record):
                requirement_report = build_requirement_report(
                    record, ballots, proposals
                )
            absent = checkpoint.get(f"round_{round_no}_absent") or []
            absent_bot_ids = [str(item) for item in absent]
    dissent: list[str] = list(current_dissent)
    dissent.extend(extra_dissent or [])
    latest = counts[-1] if counts else 0
    return DiscussionRoundState(
        current_round=record.current_round,
        budget=record.budget.model_copy(
            update={"max_rounds": record.effective_max_rounds()}
        ),
        tokens_used=int(tokens_used),
        elapsed_seconds=int(elapsed_seconds),
        hard_gate_pass_counts=counts,
        dissent_items=list(dict.fromkeys(dissent)),
        all_required_hard_gates_pass=latest == REQUIRED_HARD_GATE_COUNT,
        score_spread=spread,
        discussion_mode=record.discussion_mode,
        expected_reviews=expected_reviews,
        received_reviews=received_reviews,
        absent_bot_ids=absent_bot_ids,
        review_quorum_met=review_quorum_met,
        max_dimension_spread=max_dimension_spread,
        dimension_spreads=dimension_spread_values,
        dimension_scores=dimension_scores,
        fallback_dimensions=fallback_dimensions,
        min_single_dimension_score=min_single_dimension_score,
        requirement_report=requirement_report,
    )


def _spread_text(spread: float | None, threshold: float) -> str:
    if spread is None:
        return f"score spread unavailable (threshold {threshold:g})"
    relation = "within" if spread <= threshold else "above"
    return f"score spread {spread:g} {relation} threshold {threshold:g}"


def _dimension_red_line_met(state: DiscussionRoundState) -> bool:
    if not state.dimension_scores:
        return True
    if any(score < 3.0 for score in state.dimension_scores.values()):
        return False
    if (
        state.min_single_dimension_score is not None
        and state.min_single_dimension_score <= 2.0
    ):
        return False
    return any(score >= 4.0 for score in state.dimension_scores.values())


def _dimension_spread_met(state: DiscussionRoundState, limit: float = 1.5) -> bool:
    return state.max_dimension_spread is None or state.max_dimension_spread <= limit


def _dimension_text(state: DiscussionRoundState) -> str:
    if not state.dimension_scores:
        return ""
    scores = ", ".join(
        f"{dimension}={score:.1f}"
        for dimension, score in state.dimension_scores.items()
    )
    spread = (
        f"; max dimension spread {state.max_dimension_spread:g}"
        if state.max_dimension_spread is not None
        else ""
    )
    fallback = (
        f"; fallback: {', '.join(state.fallback_dimensions)}"
        if state.fallback_dimensions
        else ""
    )
    return f"; dimension scores: {scores}{spread}{fallback}"


def _converge_with_score_gap(
    state: DiscussionRoundState, threshold: float
) -> tuple[str, str]:
    """Threshold mode: unmet conditions get another round instead of dissent override.

    Only a fully-passing gate set within the threshold converges; everything
    else revises until ``max_rounds`` is reached, then submits forcibly.  This
    mode never returns ``no_improvement``.
    """
    dissent = list(dict.fromkeys(state.dissent_items))
    dissent_text = f"; dissent: {' | '.join(dissent)}" if dissent else ""
    latest = state.hard_gate_pass_counts[-1] if state.hard_gate_pass_counts else 0
    unmet = max(0, REQUIRED_HARD_GATE_COUNT - latest)
    spread_text = _spread_text(state.score_spread, threshold)
    spread_within = state.score_spread is not None and state.score_spread <= threshold
    dimension_text = _dimension_text(state)
    dimensions_met = _dimension_red_line_met(state) and _dimension_spread_met(state)
    if state.all_required_hard_gates_pass and spread_within and dimensions_met:
        return (
            "submit_human",
            f"all required hard gates passed; {spread_text}"
            + dimension_text
            + dissent_text,
        )
    if state.current_round >= state.budget.max_rounds:
        return (
            "submit_human",
            f"round limit reached at round {state.current_round}; "
            f"unmet hard gates: {unmet}; {spread_text}"
            + dimension_text
            + dissent_text,
        )
    return (
        "revise",
        f"convergence conditions not met: {unmet} unmet hard gate(s); "
        f"{spread_text}" + dimension_text + dissent_text,
    )


def _normal_round_gates_met(state: DiscussionRoundState) -> bool:
    """The pre-existing convergence gates, without forced/limit exits.

    Protocol 2 adds requirement evidence on top of these gates rather than
    replacing them: both must pass before a normal submission.
    """
    if not state.review_quorum_met or not state.all_required_hard_gates_pass:
        return False
    threshold = state.budget.score_gap_threshold
    if threshold is None:
        return True
    return (
        state.score_spread is not None
        and state.score_spread <= threshold
        and _dimension_red_line_met(state)
        and _dimension_spread_met(state)
    )


def should_converge(state: DiscussionRoundState) -> tuple[str, str]:
    budget = state.budget
    if budget.max_tokens is not None and state.tokens_used >= budget.max_tokens:
        return (
            "budget_exhausted",
            f"token budget reached: {state.tokens_used}/{budget.max_tokens}",
        )
    if (
        budget.max_wallclock_seconds is not None
        and state.elapsed_seconds >= budget.max_wallclock_seconds
    ):
        return (
            "budget_exhausted",
            f"wallclock budget reached: {state.elapsed_seconds}/{budget.max_wallclock_seconds}",
        )
    if state.requirement_report and state.requirement_report.get("protocol_version") == 2:
        report = state.requirement_report
        if report.get("user_decisions"):
            return "ask_user", "存在需要用户裁决的需求边界或完成条件"
        if state.discussion_mode == "two_bot_advisory":
            # One advisory round only.  A failed requirement check goes to the
            # human as unfinished; it must not auto-extend the discussion.
            if report.get("ready"):
                return "submit_human", "双 Bot 参考模式：需求完成条件均有有效证据"
            return "submit_human", "双 Bot 参考模式：需求讨论未完成，交人工处理"
        if not state.review_quorum_met:
            if state.current_round >= budget.max_rounds:
                return "submit_human", "轮次到顶：互评 Quorum 未满足，需求讨论未完成"
            return "revise", "互评 Quorum 未满足，不能判定需求完成"
        if report.get("ready") and _normal_round_gates_met(state):
            return "submit_human", "全部阻塞需求完成条件均有有效证据，且现有收敛门槛通过"
        if state.current_round >= budget.max_rounds:
            if report.get("ready"):
                return (
                    "submit_human",
                    "轮次到顶，需求证据已齐备，但现有评分门槛未达成，交人工裁决",
                )
            missing = ", ".join(report.get("blocking_item_ids") or [])
            return "submit_human", f"轮次到顶，需求讨论未完成：{missing or '存在缺项'}"
        if report.get("ready"):
            return "revise", "需求证据已齐备，但现有收敛门槛尚未满足"
        return "revise", "仍有需求条目缺证据、评审未通过或完成条件未核验"
    if state.discussion_mode == "two_bot_advisory":
        return (
            "submit_human",
            "two_bot_advisory: 提交 Leader 综合与人工审批",
        )
    if not state.review_quorum_met:
        quorum_text = (
            f"review quorum unmet: {state.received_reviews}/{state.expected_reviews} "
            "ballots; at least one proposal has no non-self review"
        )
        if state.absent_bot_ids:
            quorum_text += f"; absent: {', '.join(state.absent_bot_ids)}"
        if state.current_round >= budget.max_rounds:
            return (
                "submit_human",
                f"round limit reached with {quorum_text}",
            )
        return "revise", quorum_text
    if budget.score_gap_threshold is not None:
        return _converge_with_score_gap(state, budget.score_gap_threshold)
    dissent = list(dict.fromkeys(state.dissent_items))
    dissent_text = f"; dissent: {' | '.join(dissent)}" if dissent else ""
    latest = state.hard_gate_pass_counts[-1] if state.hard_gate_pass_counts else 0
    unmet = max(0, REQUIRED_HARD_GATE_COUNT - latest)
    if state.all_required_hard_gates_pass:
        return "submit_human", "all required hard gates passed" + dissent_text
    if unmet > 0 and len(dissent) >= unmet:
        return (
            "submit_human",
            f"{unmet} unmet hard gate(s) recorded in dissent" + dissent_text,
        )
    if state.current_round >= budget.max_rounds:
        return (
            "submit_human",
            f"round limit reached at round {state.current_round}" + dissent_text,
        )
    counts = state.hard_gate_pass_counts
    if len(counts) >= 2 and counts[-1] <= counts[-2]:
        return (
            "no_improvement",
            f"hard gate pass count did not improve: {counts[-2]} -> {counts[-1]}"
            + dissent_text,
        )
    return "revise", f"hard gates still unmet: {unmet}" + dissent_text


__all__ = [
    "REQUIRED_HARD_GATES",
    "build_round_state",
    "current_round_gate_summary",
    "should_converge",
]