"""Repair change object_id normalization for task field references."""

from __future__ import annotations

from app.discussion import planning_v2


def _repair_output(object_id: str) -> planning_v2.RepairOutput:
    return planning_v2.RepairOutput.model_validate(
        {
            "base_version": 1,
            "status": "ready",
            "resolutions": [],
            "restart_stage": "05",
            "affected_packages": ["W3"],
            "changes": [
                {
                    "object_id": object_id,
                    "original_issue": "任务输入路径不完整",
                    "change_requirement": "修正输入与交付路径",
                    "must_keep": ["保留已有验收编号"],
                }
            ],
            "rechecks": [{"opinion_id": "", "check": "重跑任务验收", "expected": "检查通过"}],
            "blockers": [],
        }
    )


def _validate(output: planning_v2.RepairOutput) -> list[str]:
    return planning_v2.validate_repair(
        output,
        plan_version=1,
        reviews={},
        package_codes=["W1", "W3"],
        task_codes=["W1-01", "W3-01"],
        acceptance_index=[],
    )


def test_repair_change_accepts_existing_task_with_field_suffix() -> None:
    assert _validate(_repair_output("W3-01.inputs")) == []
    assert _validate(_repair_output("W3-01.write_set")) == []


def test_repair_change_still_rejects_nonexistent_task_with_field_suffix() -> None:
    errors = _validate(_repair_output("W5-05.inputs"))
    assert any("W5-05" in error and "不存在" in error for error in errors)
