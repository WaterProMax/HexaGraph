from __future__ import annotations

from app.workflow.automation import automation_wait_state


def test_active_repair_is_waiting_rework_not_failure() -> None:
    assert automation_wait_state(["fixing"], task_states=["ready"]) == "waiting_rework"
    assert automation_wait_state(["reverifying"], task_states=["blocked"]) == "waiting_rework"


def test_decision_problem_or_gate_is_waiting_decision() -> None:
    assert automation_wait_state(["needs_decision"]) == "waiting_decision"
    assert automation_wait_state(["planned"]) == "waiting_decision"
    assert automation_wait_state([], pending_gates=1) == "waiting_decision"


def test_no_wait_when_everything_is_closed() -> None:
    assert automation_wait_state(["resolved", "rejected", "accepted_risk"]) == ""
    assert automation_wait_state([], pending_gates=0) == ""


def test_resolved_problem_does_not_mask_a_second_open_problem() -> None:
    assert automation_wait_state(["resolved", "fixing"]) == "waiting_rework"
    assert automation_wait_state(["resolved", "needs_decision"]) == "waiting_decision"

def test_workflow_rework_defaults_are_closed_and_compatible() -> None:
    from app.settings import load_limits

    limits = load_limits()
    rework = limits["workflow_rework"]
    assert rework["enabled"] is True
    assert rework["auto_same_baseline_repair"] is False
    assert rework["environment_retries_left"] == 3
    # The old repair counter is reused, not duplicated.
    assert "max_repair_rounds" not in rework
    assert limits["orchestrator"]["max_repair_rounds"] == 6
