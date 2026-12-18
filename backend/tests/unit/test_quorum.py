from __future__ import annotations

from types import SimpleNamespace

from app.discussion.converge import _gate_summary, _review_quorum
from app.discussion.models import DiscussionBudget, DiscussionSession, ReviewBallot


def _record(*proposers: str) -> DiscussionSession:
    return DiscussionSession(
        session_id="s1",
        project_id="p1",
        leader_bot_id="leader",
        participant_bot_ids=["leader", *proposers],
        proposer_bot_ids=list(proposers),
        status="cross_review",
        current_round=1,
        budget=DiscussionBudget(max_rounds=3, score_gap_threshold=2.0),
        requirement_snapshot_hash="hash",
    )


def _proposal(proposal_id: str) -> SimpleNamespace:
    return SimpleNamespace(proposal_id=proposal_id, payload={})


def _ballot(reviewer: str, proposal: str) -> ReviewBallot:
    return ReviewBallot(
        reviewer_bot_id=reviewer,
        proposal_id=proposal,
        scores={"value": 3, "feasibility": 3, "testability": 3, "clarity": 3},
        score_justification={key: "理由" for key in ("value", "feasibility", "testability", "clarity")},
        hard_gate_results={
            "coverage": True,
            "conflicts_closed_or_recorded": True,
            "evidence_complete": True,
        },
        dissent_items=[],
    )


def test_three_proposers_missing_one_reviewer_four_of_six_passes() -> None:
    proposals = [_proposal("p1"), _proposal("p2"), _proposal("p3")]
    reviews = {
        "p1": [_ballot("c", "p1")],
        "p2": [_ballot("a", "p2")],
        "p3": [_ballot("a", "p3"), _ballot("c", "p3")],
    }
    expected, received, met = _review_quorum(_record("a", "b", "c"), proposals, reviews)
    assert (expected, received) == (6, 4)
    assert met is True


def test_proposal_with_zero_ballots_fails_quorum() -> None:
    proposals = [_proposal("p1"), _proposal("p2"), _proposal("p3")]
    reviews = {
        "p1": [],
        "p2": [_ballot("a", "p2"), _ballot("c", "p2")],
        "p3": [_ballot("a", "p3"), _ballot("c", "p3")],
    }
    _expected, _received, met = _review_quorum(_record("a", "b", "c"), proposals, reviews)
    assert met is False
    summary = _gate_summary(reviews, review_quorum_met=met)
    assert summary == {
        "coverage": False,
        "conflicts_closed_or_recorded": False,
        "evidence_complete": False,
    }


def test_two_of_six_fails_quorum() -> None:
    proposals = [_proposal("p1"), _proposal("p2"), _proposal("p3")]
    reviews = {
        "p1": [_ballot("a", "p1")],
        "p2": [_ballot("a", "p2")],
        "p3": [],
    }
    _expected, received, met = _review_quorum(_record("a", "b", "c"), proposals, reviews)
    assert received == 2
    assert met is False


def test_two_bot_advisory_each_proposal_has_one_valid_ballot() -> None:
    proposals = [_proposal("p1"), _proposal("p2")]
    reviews = {"p1": [_ballot("b", "p1")], "p2": [_ballot("a", "p2")]}
    expected, received, met = _review_quorum(_record("a", "b"), proposals, reviews)
    assert (expected, received) == (2, 2)
    assert met is True


def test_two_bot_mode_expected_matches_one_ballot_per_proposal() -> None:
    proposals = [_proposal("p1"), _proposal("p2")]
    reviews = {"p1": [_ballot("b", "p1")], "p2": []}
    _expected, _received, met = _review_quorum(_record("a", "b"), proposals, reviews)
    assert met is False