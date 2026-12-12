from __future__ import annotations

import json
from pathlib import Path

from app.discussion.spec_linter import (
    duplicate_feature_groups,
    extract_proposal_features,
    lint_synthesized_spec,
)

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "discussion_sessions"
    / "02a3ce92.json"
)


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _features(data: dict):
    features = []
    for proposal in data["proposals"]:
        features.extend(
            extract_proposal_features(
                proposal["proposal_id"],
                proposal["short_id"],
                proposal["author_name"],
                proposal["body_md"],
            )
        )
    return features


def _lint(data: dict, spec: str | None = None):
    return lint_synthesized_spec(
        spec if spec is not None else data["spec"],
        proposal_features=_features(data),
        unresolved_dissent=[],
        resolved_dissent=data["resolved_dissent"],
        declared_dissent=data["declared_dissent"],
    )


def test_real_02a3ce92_spec_has_zero_dedup_false_positives() -> None:
    data = _fixture()
    assert duplicate_feature_groups(data["spec"]) == []
    result = _lint(data)
    assert result.uncovered_features == []
    assert not any(issue.code == "duplicate_feature" for issue in result.issues)
    assert not any(issue.code == "feature_coverage" for issue in result.issues)


def test_real_02a3ce92_spec_catches_process_residue_in_both_dynamic_sections() -> None:
    result = _lint(_fixture())
    residue_sections = {
        issue.section
        for issue in result.issues
        if issue.code == "process_residue"
    }
    assert "本版不做" in residue_sections
    assert "还没定的问题" in residue_sections
    assert "概述" in residue_sections
    assert not result.ok


def test_silently_removed_feature_is_a_coverage_error() -> None:
    data = _fixture()
    removed = "F-10 隐私字段脱敏与未脱敏查看留痕"
    lines = [
        line
        for line in data["spec"].splitlines()
        if not line.startswith(f"- {removed}")
    ]
    assert len(lines) == len(data["spec"].splitlines()) - 1
    result = _lint(data, "\n".join(lines))
    coverage = [issue for issue in result.issues if issue.code == "feature_coverage"]
    assert coverage, result.issues
    assert any("F-10" in issue.message or "F-11" in issue.message for issue in coverage)


def test_cross_proposal_feature_id_spoof_is_rejected() -> None:
    data = _fixture()
    # Zy's proposal ends at F-09; citing Zy's F-10 is a concrete cross-proposal
    # spoof even though another proposal does have an F-10.
    spoofed = data["spec"].replace("方案 Zy 的 F-09", "方案 Zy 的 F-10")
    assert spoofed != data["spec"]
    result = _lint(data, spoofed)
    invalid = [issue for issue in result.issues if issue.code == "invalid_feature_source"]
    assert invalid, result.issues
    assert any("Zy" in issue.message and "F-10" in issue.message for issue in invalid)


def test_missing_section_is_an_error() -> None:
    data = _fixture()
    spec = data["spec"].replace("## 概述", "## 背景")
    result = _lint(data, spec)
    assert any(
        issue.code == "missing_section" and issue.section == "概述"
        for issue in result.issues
    )


def test_bold_backtick_and_multiline_sources_are_accepted() -> None:
    spec = """## 1. 概述
座位查询与预约系统。

## 2. 功能列表
1. **F-01 座位查询**：查看空闲座位。
   **来源：方案 Alice#p1 的 F-01, F-02**
2. `F-02` 预约：选定时间段预约。来源：方案 Alice#p1 的 F-02

## 3. 本版不做
不做跨校区。

## 4. 验收标准
给定空闲座位，当用户预约，则生成一条预约记录（F-02）。

## 5. 非功能需求
本版不承诺额外非功能指标。

## 6. 还没定的问题
无。
"""
    from app.discussion.spec_linter import ProposalFeature

    features = [
        ProposalFeature(
            proposal_id="p1",
            short_id="p1",
            author_name="Alice",
            code="F-01",
            title="座位查询",
            desc="查看空闲座位。",
        ),
        ProposalFeature(
            proposal_id="p1",
            short_id="p1",
            author_name="Alice",
            code="F-02",
            title="预约",
            desc="选定时间段预约。",
        ),
    ]
    result = lint_synthesized_spec(
        spec,
        proposal_features=features,
        unresolved_dissent=[],
        resolved_dissent=[],
        declared_dissent=[],
    )
    assert result.ok, result.issues


def test_empty_declared_dissent_still_fails_fidelity() -> None:
    spec = """## 概述
座位查询与预约系统。

## 功能列表
- F-01 座位查询：查看空闲座位。来源：方案 Alice 的 F-01。

## 本版不做
不做跨校区。

## 验收标准
给定空闲座位，当用户查询，则显示可用座位（F-01）。

## 非功能需求
本版不承诺额外非功能指标。

## 还没定的问题
无。
"""
    from app.discussion.spec_linter import ProposalFeature

    result = lint_synthesized_spec(
        spec,
        proposal_features=[
            ProposalFeature(
                proposal_id="p1",
                short_id="p1",
                author_name="Alice",
                code="F-01",
                title="座位查询",
                desc="查看空闲座位。",
            )
        ],
        unresolved_dissent=["是否支持跨校区查询存在分歧"],
        resolved_dissent=[],
        declared_dissent=[],
    )
    fidelity = [issue for issue in result.issues if issue.code == "dissent_fidelity"]
    assert len(fidelity) == 2, fidelity
    assert any("dissent_items" in issue.message for issue in fidelity)


def test_clean_spec_passes() -> None:
    spec = """## 概述
座位查询与预约系统，解决期末周抢座问题。

## 功能列表
- F-01 座位查询：查看空闲座位。来源：方案 Alice 的 F-01。
- F-02 预约：选定时间段预约。来源：方案 Alice 的 F-02。

## 本版不做
不做跨校区。

## 验收标准
给定空闲座位，当用户预约，则生成一条预约记录（F-02）。

## 非功能需求
本版不承诺额外非功能指标。

## 还没定的问题
无。
"""
    features = [
        {
            "proposal_id": "p1",
            "short_id": "p1",
            "author_name": "Alice",
            "code": "F-01",
            "title": "座位查询",
            "desc": "查看空闲座位。",
        },
        {
            "proposal_id": "p1",
            "short_id": "p1",
            "author_name": "Alice",
            "code": "F-02",
            "title": "预约",
            "desc": "选定时间段预约。",
        },
    ]
    from app.discussion.spec_linter import ProposalFeature

    result = lint_synthesized_spec(
        spec,
        proposal_features=[ProposalFeature(**item) for item in features],
        unresolved_dissent=[],
        resolved_dissent=[],
        declared_dissent=[],
    )
    assert result.ok, result.issues