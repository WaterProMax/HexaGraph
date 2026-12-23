from __future__ import annotations

import copy

import pytest

from app.workflow.rework.retry import (
    auto_rework_decision,
    classify_execution_outcome,
    step_limit_continuation,
    tool_loop_detected,
)


def _run(*, auto=False):
    return {
        "id": "run-1",
        "limits": {
            "orchestrator": {"max_repair_rounds": 4, "run_token_budget": 1000},
            "workflow_rework": {"auto_same_baseline_repair": auto},
        },
        "rework_blockers": {},
    }


def test_step_exhaustion_is_not_misclassified_as_code_defect():
    assert classify_execution_outcome(output="max tool steps") == "tool_step_limit"
    assert classify_execution_outcome(exception_name="TimeoutError") == "model_exception"
    assert classify_execution_outcome(output="当前主机找不到命令: foo", error_category="command_unavailable") == "environment_failure"
    assert classify_execution_outcome(output="plan missing dependency", kind="任务描述问题") == "plan_gap"
    assert classify_execution_outcome(output="execution authorization missing", status_code=403) == "unauthorized"
    assert classify_execution_outcome(output="token budget exhausted", budget_exceeded=True) == "budget_exhausted"
    assert classify_execution_outcome(output="AssertionError: expected 1 got 2", exit_code=1) == "code_defect"


def test_auto_rework_requires_explicit_authorization_and_is_persisted_bounded():
    run = _run(auto=True)
    task = {"code": "T-01", "repair_rounds": 0}
    denied = auto_rework_decision(run, task, "code_defect", "sig-1", authorized=False)
    assert denied["allowed"] is False
    assert denied["reason"] == "authorization_required"
    first = auto_rework_decision(run, task, "code_defect", "sig-1", authorized=True)
    assert first["allowed"] is True and first["count"] == 1
    # A new attempt / same-origin problem / refresh must not reset the counter.
    task["attempt"] = {"attempt_id": "new-attempt"}
    task["auto_rework"] = copy.deepcopy(task["auto_rework"])
    second = auto_rework_decision(run, task, "code_defect", "sig-1", authorized=True)
    assert second["allowed"] is True and second["count"] == 2
    third = auto_rework_decision(run, task, "code_defect", "sig-1", authorized=True)
    assert third["allowed"] is False
    assert third["reason"] in {"auto_rework_limit", "repeated_failure"}
    assert third["count"] == 2
    # Explicitly disabled or revoked authorization also denies.
    run_disabled = _run(auto=False)
    assert auto_rework_decision(run_disabled, {"code": "T-01"}, "code_defect", "sig", authorized=True)["allowed"] is False
    # Requirement changes / major replan / write-set expansion never auto-route.
    for risky in ("plan_gap", "spec_ambiguity", "design_gap", "merge_conflict", "environment_failure"):
        assert auto_rework_decision(_run(auto=True), {"code": "T-01"}, risky, "sig", authorized=True)["allowed"] is False


def test_existing_stricter_repair_limit_is_respected():
    run = _run(auto=True)
    run["limits"]["orchestrator"]["max_repair_rounds"] = 1
    task = {"code": "T-01", "repair_rounds": 1}
    decision = auto_rework_decision(run, task, "code_defect", "sig", authorized=True)
    assert decision["allowed"] is False


def test_tool_loop_detects_repeated_failed_args_but_not_progress():
    failed_repeat = [
        {"name": "run_command", "status": "ok", "input_summary": "python -m pytest tests/test_a.py",
         "output_summary": "exit=1; FAILED tests/test_a.py::test_x"},
    ] * 3
    assert tool_loop_detected(failed_repeat) is True
    passing_checks = [
        {"name": "run_command", "status": "ok", "input_summary": "python -m pytest tests/test_a.py",
         "output_summary": "exit=0; 2 passed"},
    ] * 3
    assert tool_loop_detected(passing_checks) is False
    writes = [
        {"name": "write_file", "status": "ok", "input_summary": "src/app.py; 100 chars", "output_summary": "ok"},
        {"name": "run_command", "status": "ok", "input_summary": "python -m pytest -q",
         "output_summary": "exit=1; failed"},
    ]
    assert tool_loop_detected(writes) is False


def test_step_limit_continuation_only_with_progress_and_budget_once():
    run = {"limits": {"orchestrator": {"run_token_budget": 1000}}, "tokens_used": 100}
    task = {"attempt": {"baseline_hashes": {"PLAN": "p1"}}, "repair_rounds": 0}
    progress_steps = [{"name": "write_file", "status": "ok", "input_summary": "src/app.py; 50 chars",
                       "output_summary": "ok"}]
    assert step_limit_continuation(run, task, progress_steps)["allowed"] is True
    task["step_limit_continuations"] = {"p1": 1}
    assert step_limit_continuation(run, task, progress_steps)["allowed"] is False
    no_progress = [{"name": "run_command", "status": "ok", "input_summary": "python -m pytest -q",
                    "output_summary": "exit=1; failed"}]
    task2 = {"attempt": {"baseline_hashes": {"PLAN": "p1"}}, "repair_rounds": 0}
    assert step_limit_continuation(run, task2, no_progress)["allowed"] is False
    exhausted = {"limits": {"orchestrator": {"run_token_budget": 100}}, "tokens_used": 100}
    assert step_limit_continuation(exhausted, task2, progress_steps)["allowed"] is False
