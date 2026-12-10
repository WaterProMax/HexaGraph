from __future__ import annotations

import json

from app.discussion.round_summary import input_mode, summary_blocks


def test_default_input_mode_is_json_only(monkeypatch) -> None:
    monkeypatch.delenv("TEST3_DISCUSSION_INPUT_MODE", raising=False)
    assert input_mode() == "json_only"


def test_input_mode_can_fall_back_to_full(monkeypatch) -> None:
    monkeypatch.setenv("TEST3_DISCUSSION_INPUT_MODE", "full")
    assert input_mode() == "full"
    monkeypatch.setenv("TEST3_DISCUSSION_INPUT_MODE", "nonsense")
    assert input_mode() == "json_only"


def test_summary_blocks_expose_only_the_json_summary() -> None:
    summary = {
        "round": 1,
        "consensus": ["只做查询与上报"],
        "proposals": [
            {
                "author": "pm",
                "total": 16.0,
                "scores": {"value": 4, "feasibility": 4, "testability": 4, "clarity": 4},
                "strengths": ["范围聚焦"],
                "gaps": ["缺多人上报合并规则"],
                "key_points": ["F-02 需要余量换算"],
            }
        ],
        "unresolved": ["空位数据来源未定"],
        "next_focus": ["定义换算表"],
        "directive": "统一口径",
    }
    blocks = summary_blocks(summary)
    assert len(blocks) == 1
    block = blocks[0]
    assert '<资料 name="本轮总结 JSON">' in block
    # The next round must never be handed another bot's proposal body or a raw ballot.
    assert "他人方案" not in block
    assert "你收到的评审" not in block
    assert "上一版方案" not in block and "上一版规格" not in block
    payload = json.loads(block.split("\n", 1)[1].rsplit("\n", 1)[0])
    assert payload["proposals"][0]["author"] == "pm"
    assert payload["directive"] == "统一口径"


def test_fallback_summary_is_deterministic_when_the_model_is_unavailable() -> None:
    from app.discussion.round_summary import _fallback_summary

    material = {
        "round": 2,
        "requirement": "x",
        "proposals": [{"author": "pm", "body": "a"}, {"author": "dev", "body": "b"}],
        "reviews": [
            {
                "proposal_author": "pm",
                "reviewer": "dev",
                "scores": {"value": 4, "feasibility": 3, "testability": 4, "clarity": 5},
                "justification": {},
                "hard_gate_results": {},
                "dissent_items": ["状态命名待定"],
            },
            {
                "proposal_author": "dev",
                "reviewer": "pm",
                "scores": {"value": 4, "feasibility": 4, "testability": 4, "clarity": 4},
                "justification": {},
                "hard_gate_results": {},
                "dissent_items": [],
            },
        ],
    }
    summary = _fallback_summary(material)
    assert summary.round == 2
    assert [p.author for p in summary.proposals] == ["pm", "dev"]
    assert summary.proposals[0].scores["value"] == 4
    assert summary.proposals[0].total == 16
    assert "状态命名待定" in summary.unresolved
