"""08 localization, PATCH replacement, and bounded recovery."""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

from app.discussion.planning_v2_1 import blockers_disguise_format, snapshot_from_controlled
from app.discussion.planning_v2_1_repair import (
    apply_patch,
    begin_substage,
    consume_repair_budget,
    execute_repair_plan,
    impact,
    new_repair_budget,
    note_upstream,
)


def _cases():
    path = Path(__file__).resolve().parents[3] / "scripts" / "planning_v2_eval_cases.py"
    spec = importlib.util.spec_from_file_location("planning_v2_eval_cases", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _c05_snapshot() -> dict:
    cases = _cases()
    _spec, design, _body = cases._record_spec_design()
    fixture = cases.controlled_record_fixture(
        goal="用户保存记录后重新打开仍看到最新内容",
        observation_1="保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
        task_descriptions={"L1:tests/test_record.py": "只验证点击保存后显示成功提示，不检查重新打开读取"},
        task_criteria={"L1:tests/test_record.py": "断言页面出现保存成功提示"},
    )
    return snapshot_from_controlled(
        {"packages": fixture["packages"], "strategy": fixture["strategy"], "tasks": fixture["tasks"]},
        design=design,
        salt="c05",
    )


def _grant(snapshot: dict, package: str, substage: str = "05C") -> dict:
    return next(
        row
        for row in snapshot["catalog"]
        if row["package"] == package and row["substage"] == substage
    )


def _repair(grant: dict, *, must_keep: list[str] | None = None) -> dict:
    return {
        "base_version": 1,
        "status": "ready",
        "resolutions": [{"opinion_id": "PR-001", "disposition": "拟修复", "rationale": "补上重新打开读取断言", "evidence": ""}],
        "changes": [
            {
                "target_id": grant["target_id"],
                "object_id": grant["object_id"],
                "original_issue": "W2-01 只断言保存成功提示",
                "change_requirement": "只改 W2-01 的验收，保留 C1、W1 和 W3",
                "must_keep": must_keep or ["保留 C1", "保留 W1", "保留 W3"],
            }
        ],
        "rechecks": [{"opinion_id": "PR-001", "check": "重新检查 W2-01 验收", "expected": "断言重新打开仍看到已保存内容"}],
        "blockers": [],
    }


def _patched_acceptance(grant: dict) -> list[dict]:
    original = copy.deepcopy(grant["base_row"]["acceptance"])
    original[0]["pass_criteria"] = "断言保存成功且重新打开仍看到刚才保存的内容"
    return original


def test_c05_assertion_only_keeps_w1_and_w3() -> None:
    snapshot = _c05_snapshot()
    before = {code: copy.deepcopy(package) for code, package in snapshot["packages"].items()}
    grant = _grant(snapshot, "W2")
    result = execute_repair_plan(
        snapshot,
        _repair(grant),
        [
            {
                "base_version": 1,
                "target_id": grant["target_id"],
                "base_digest": grant["base_digest"],
                "replacements": {"acceptance": _patched_acceptance(grant)},
            }
        ],
    )
    assert result["ok"] is True
    assert result["targeted_packages"] == ["W2"]
    assert result["generation_calls"] == []
    assert result["patch_calls"] == [{"package": "W2", "target_id": grant["target_id"]}]
    assert result["reviews_reused"] is False
    assert result["recheck"] == ["program", "product", "technical"]
    assert result["original_digests"]["W1"] == result["package_digests"]["W1"]
    assert result["original_digests"]["W3"] == result["package_digests"]["W3"]
    assert result["original_digests"]["W2"] != result["package_digests"]["W2"]
    assert before["W1"] == snapshot["packages"]["W1"]
    assert before["W3"] == snapshot["packages"]["W3"]
    updated = result["snapshot"]["packages"]["W2"]["substages"]["05C"]["output"]["checks"][0]
    assert "重新打开" in updated["acceptance"][0]["pass_criteria"]
    assert updated["acceptance"][0]["from_criterion"] == grant["base_row"]["acceptance"][0]["from_criterion"]


def test_contract_change_propagates_to_direct_consumers() -> None:
    snapshot = _c05_snapshot()
    candidate = copy.deepcopy(snapshot)
    artifact = next(row for row in candidate["registry"]["artifacts"] if row["kind"] == "file")
    artifact["ref"] = "src/storage.py"
    scope = impact(snapshot, candidate, snapshot["registry"])
    assert "W2" in scope["regenerate_packages"] or "W2" in scope["revalidate_bindings"]
    assert scope["safe"] is True


def test_patch_atomicity_and_evidence_only() -> None:
    snapshot = _c05_snapshot()
    grant = _grant(snapshot, "W2")
    original = copy.deepcopy(snapshot)
    stale = apply_patch(
        snapshot,
        grant,
        {
            "base_version": 1,
            "target_id": grant["target_id"],
            "base_digest": "stale",
            "replacements": {"acceptance": _patched_acceptance(grant)},
        },
    )
    assert stale["ok"] is False
    assert any("原摘要已过期" in item for item in stale["errors"])
    assert snapshot == original
    conflict = apply_patch(
        {**snapshot, "snapshot_token": "other"},
        grant,
        {
            "base_version": 1,
            "target_id": grant["target_id"],
            "base_digest": grant["base_digest"],
            "replacements": {"acceptance": _patched_acceptance(grant)},
        },
    )
    assert conflict["ok"] is False
    assert any("并发冲突" in item for item in conflict["errors"])
    extra = apply_patch(
        snapshot,
        grant,
        {
            "base_version": 1,
            "target_id": grant["target_id"],
            "base_digest": grant["base_digest"],
            "replacements": {"acceptance": _patched_acceptance(grant)},
            "unexpected": True,
        },
    )
    assert extra["ok"] is False
    wrong = apply_patch(
        snapshot,
        grant,
        {
            "base_version": 1,
            "target_id": "TGT-not-this",
            "base_digest": grant["base_digest"],
            "replacements": {"acceptance": _patched_acceptance(grant)},
        },
    )
    assert wrong["ok"] is False
    unauthorized = apply_patch(
        snapshot,
        {**grant, "authorized": False},
        {
            "base_version": 1,
            "target_id": grant["target_id"],
            "base_digest": grant["base_digest"],
            "replacements": {"acceptance": _patched_acceptance(grant)},
        },
    )
    assert unauthorized["ok"] is False
    dropped = copy.deepcopy(_patched_acceptance(grant))
    dropped[0]["from_criterion"] = "AC-999"
    omitted = apply_patch(
        snapshot,
        grant,
        {
            "base_version": 1,
            "target_id": grant["target_id"],
            "base_digest": grant["base_digest"],
            "replacements": {"acceptance": dropped},
        },
    )
    assert omitted["ok"] is False
    assert any("漏项" in item for item in omitted["errors"])
    assert snapshot["packages"] == original["packages"]
    issue = {"stage": "05B", "object_id": "W2-01", "missing": "文件", "impact": "无法验收"}
    assert note_upstream(snapshot, issue) is True
    assert note_upstream(snapshot, issue) is False
    evidence = execute_repair_plan(
        original,
        {
            "base_version": 1,
            "status": "evidence_only",
            "resolutions": [{"opinion_id": "PR-001", "disposition": "已有证据", "rationale": "已有反证", "evidence": "测试覆盖重新打开"}],
            "changes": [],
            "rechecks": [{"opinion_id": "PR-001", "check": "复核证据", "expected": "证据仍成立"}],
            "blockers": [],
        },
    )
    assert evidence["ok"] is True
    assert evidence["auto_pass"] is False
    assert evidence["generation_calls"] == []
    assert evidence["snapshot"]["reviews"] == {}
    assert evidence["snapshot"]["packages"]["W2"]["substages"]["05C"] == original["packages"]["W2"]["substages"]["05C"]
    escalated = execute_repair_plan(
        original,
        {
            "base_version": 1,
            "status": "blocked",
            "resolutions": [{"opinion_id": "PR-001", "disposition": "需裁决", "rationale": "两条验收互相否定", "evidence": ""}],
            "changes": [],
            "rechecks": [],
            "blockers": [{"code": "B1", "evidence": ["两条批准验收冲突"], "impact": "无法同时满足", "needed": "业务裁决", "owner": "提出人"}],
        },
    )
    assert escalated["status"] == "needs_human"
    assert escalated["snapshot"]["packages"] == original["packages"]


def test_null_upstream_issue_does_not_reject_a_patch() -> None:
    snapshot = _c05_snapshot()
    grant = _grant(snapshot, "W2")
    reply = {
        "base_version": 1,
        "target_id": grant["target_id"],
        "base_digest": grant["base_digest"],
        "replacements": {"acceptance": _patched_acceptance(grant)},
        "upstream_issue": None,
    }
    result = apply_patch(snapshot, grant, reply)
    assert result["ok"] is True, result["errors"]
    assert snapshot["packages"]["W2"]["substages"]["05C"]["output"]["checks"][0]["acceptance"] == grant["base_row"]["acceptance"]


def test_in_package_write_conflict_is_not_a_business_block() -> None:
    engineering = {
        "code": "multiple_writers_to_same_file",
        "evidence": ["L1、L2 不允许多任务并发写同一文件 src/app.js"],
        "impact": "无法确定唯一发布者",
        "needed": "用 depends_on 串行",
        "owner": "Leader",
    }
    quoted = {
        "code": "B-001",
        "evidence": ["validation_feedback: 虚构输入: app/services/store.py 不是 L2 的本包上游输出"],
        "impact": "绑定无效",
        "needed": "修正 local_inputs",
        "owner": "M1",
    }
    business = {
        "code": "B-9",
        "evidence": ["批准验收要求失败后退款，另一条批准验收要求失败后不退款"],
        "impact": "两条业务规则冲突，无法同时实现",
        "needed": "业务负责人裁决",
        "owner": "提出人",
    }
    assert blockers_disguise_format([engineering]) is True
    assert blockers_disguise_format([quoted]) is True
    assert blockers_disguise_format([business]) is False


def test_no_retry_budget_reset() -> None:
    budget = new_repair_budget(4, round_index=1)
    assert consume_repair_budget(budget, 2, reason="05C", substage="05C") is True
    begin_substage(budget, "05B")
    assert budget["used"] == 2
    assert consume_repair_budget(budget, 2, reason="05B", substage="05B") is True
    assert consume_repair_budget(budget, 1, reason="overflow", substage="05B") is False
