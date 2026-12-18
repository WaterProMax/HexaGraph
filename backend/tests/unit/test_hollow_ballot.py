from __future__ import annotations

from app.discussion import driver
from app.discussion.models import ReviewBallot


def _ballot(justification: str, *, gate: bool = True, dissent: list[str] | None = None) -> ReviewBallot:
    return ReviewBallot(
        reviewer_bot_id="qa",
        proposal_id="p1",
        scores={"value": 4, "feasibility": 4, "testability": 4, "clarity": 4},
        score_justification={
            "value": "痛点明确。",
            "feasibility": "依赖数据库约束。",
            "testability": justification,
            "clarity": "结构清楚。",
        },
        hard_gate_results={
            "coverage": gate,
            "conflicts_closed_or_recorded": gate,
            "evidence_complete": gate,
        },
        dissent_items=dissent or [],
    )


def test_hollow_ballot_requires_concrete_primary_reason() -> None:
    assert driver._is_hollow_ballot(_ballot("结构清楚，内容完整。"), "testability") is True
    assert (
        driver._is_hollow_ballot(
            _ballot("F-02 的验收缺少失败路径，未说明冲突时如何回滚。"),
            "testability",
        )
        is False
    )
    assert (
        driver._is_hollow_ballot(
            _ballot("验收标准没有覆盖断网边界和重试场景。"), "testability"
        )
        is False
    )


def test_hollow_ballot_ignores_ballots_with_dissent_or_failed_gate() -> None:
    assert (
        driver._is_hollow_ballot(_ballot("结构清楚。", dissent=["存在范围分歧"]), "testability")
        is False
    )
    assert driver._is_hollow_ballot(_ballot("结构清楚。", gate=False), "testability") is False


def test_hollow_ballot_ignores_generic_no_problem_compliments() -> None:
    assert driver._is_hollow_ballot(_ballot("内容完整，无明显问题。"), "testability") is True
    assert driver._is_hollow_ballot(_ballot("提升空间不大。"), "testability") is True
    assert driver._is_hollow_ballot(_ballot("边界处理良好。"), "testability") is True


def test_hollow_ballot_uses_the_reviewers_primary_dimension() -> None:
    ballot = _ballot("F-02 可测试，但缺并发边界。")
    ballot.score_justification["value"] = "没有引用编号。"
    assert driver._is_hollow_ballot(ballot, "value") is True
    assert driver._is_hollow_ballot(ballot, "testability") is False