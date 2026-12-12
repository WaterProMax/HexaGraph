from __future__ import annotations

from app.discussion.post_review import (
    arbitrate,
    normalize_verdict,
    post_review_payload,
    select_reviewers,
)
from app.schemas.bot import BotInstance


def _bot(name: str, role: str, dimension: str | None = None) -> BotInstance:
    return BotInstance(
        bot_id=name,
        display_name=name,
        role_template=role,
        provider_ref="dashscope",
        model="qwen-plus",
        slot="coder",
        secret_ref="DASHSCOPE_API_KEY",
        tool_policy=[],
        skill_bindings=[],
        primary_dimension=dimension,
    )


def _payload(category: str = "missing_user_decision", target: str = "F-06") -> dict:
    return {
        "approved": False,
        "blocking_issues": [
            {"category": category, "target": target, "reason": "用户要求未落实。"}
        ],
        "non_blocking_notes": [],
        "dimension_verdicts": {"feasibility": "blocked"},
        "summary": "阻塞",
    }


def test_invalid_category_and_missing_target_are_demoted() -> None:
    verdict = normalize_verdict(
        {
            "approved": False,
            "blocking_issues": [
                {"category": "style", "target": "F-06", "reason": "措辞不好"},
                {"category": "missing_user_decision", "target": "", "reason": "无目标"},
            ],
        },
        "qa",
    )
    assert verdict.blocking_issues == []
    assert len(verdict.non_blocking_notes) >= 2
    assert verdict.approved is False


def test_approved_false_without_valid_block_is_not_blocking() -> None:
    verdict = normalize_verdict(
        {"approved": False, "blocking_issues": [], "non_blocking_notes": []}, "qa"
    )
    decision = arbitrate([verdict])
    assert decision.blocked is False
    assert any("没有合法阻塞项" in note for note in decision.notes)


def test_one_reviewer_any_valid_block_blocks() -> None:
    verdict = normalize_verdict(_payload(), "qa")
    decision = arbitrate([verdict])
    assert decision.blocked is True
    assert decision.issues[0].target == "F-06"


def test_two_reviewers_both_block_blocks() -> None:
    decision = arbitrate(
        [normalize_verdict(_payload(), "qa"), normalize_verdict(_payload(), "backend")]
    )
    assert decision.blocked is True
    assert len(decision.issues) == 2


def test_two_reviewers_single_high_risk_block_blocks() -> None:
    approved = normalize_verdict({"approved": True, "blocking_issues": []}, "qa")
    blocked = normalize_verdict(_payload("internal_contradiction"), "backend")
    decision = arbitrate([approved, blocked])
    assert decision.blocked is True


def test_two_reviewers_single_non_high_risk_block_is_high_priority_note() -> None:
    approved = normalize_verdict({"approved": True, "blocking_issues": []}, "qa")
    blocked = normalize_verdict(_payload("untestable_or_infeasible"), "backend")
    decision = arbitrate([approved, blocked])
    assert decision.blocked is False
    assert decision.issues == []
    assert decision.high_priority_notes
    assert "高优提示" in decision.high_priority_notes[0]


def test_demoted_single_block_is_serialized_as_non_blocking_note() -> None:
    approved = normalize_verdict({"approved": True, "blocking_issues": []}, "qa")
    blocked = normalize_verdict(_payload("untestable_or_infeasible"), "backend")
    decision = arbitrate([approved, blocked])
    assert decision.blocked is False
    payload = post_review_payload(decision)
    assert all(not item["blocking_issues"] for item in payload)
    notes = [note for item in payload for note in item["non_blocking_notes"]]
    assert any("高优提示" in note for note in notes)


def test_reviewer_selection_prefers_testability_then_feasibility() -> None:
    bots = [
        _bot("leader", "leader"),
        _bot("pm", "pm"),
        _bot("dev", "backend"),
        _bot("qa", "qa"),
        _bot("coder", "coder"),
    ]
    selected = select_reviewers(
        bots,
        leader_bot_id="leader",
        proposer_bot_ids=["pm", "dev", "qa", "coder"],
    )
    assert [bot.bot_id for bot in selected] == ["qa", "coder"]


def test_reviewer_selection_returns_empty_without_eligible_roles() -> None:
    bots = [_bot("leader", "leader"), _bot("dev", "developer")]
    selected = select_reviewers(
        bots, leader_bot_id="leader", proposer_bot_ids=["dev"]
    )
    assert selected == []