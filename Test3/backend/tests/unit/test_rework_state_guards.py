from __future__ import annotations

import pytest

from app.errors import IllegalTransition
from app.orchestrator.states import can_transition, next_task_state
from app.orchestrator.transition import apply_transition
from app.workflow.rework.policy import (
    BlockerView,
    dispatch_allowed,
    stale_to_ready_guard,
    verification_is_not_skip,
)


def _task(state: str = "ready") -> dict:
    return {"code": "T-01", "state": state, "revision": 1}


def test_problem_blocker_events_are_legal_and_reversible() -> None:
    for state in ("pending", "ready", "running", "verifying"):
        assert next_task_state(state, "problem_blocked") == "blocked"
    assert next_task_state("blocked", "problem_unblocked") == "pending"


def test_repair_requested_reopens_finished_and_failed_tasks() -> None:
    for state in ("done", "failed", "needs_human", "blocked", "ready"):
        assert next_task_state(state, "repair_requested") == "ready"


def test_unknown_event_is_rejected_not_ignored() -> None:
    assert not can_transition("done", "problem_blocked")
    with pytest.raises(IllegalTransition):
        next_task_state("done", "problem_blocked")
    task = _task("done")
    with pytest.raises(IllegalTransition):
        apply_transition(task, "problem_blocked")
    assert task["state"] == "done"


def test_apply_transition_bumps_revision_only_on_success() -> None:
    task = _task("ready")
    apply_transition(task, "problem_blocked")
    assert task["state"] == "blocked"
    assert task["revision"] == 2


def test_verification_requested_keeps_verifying_and_failed_is_not_skip() -> None:
    assert next_task_state("verifying", "verification_requested") == "verifying"
    assert next_task_state("verifying", "verification_failed") == "failed"
    assert verification_is_not_skip("failed")
    assert verification_is_not_skip("unknown")
    assert not verification_is_not_skip("skipped")


def test_own_reverify_lane_bypasses_only_its_own_problem_blocker() -> None:
    blockers = [
        BlockerView(task_code="T-01", owner_kind="problem", owner_id="P-1", reason="own"),
        BlockerView(task_code="T-01", owner_kind="problem", owner_id="P-2", reason="other"),
    ]
    allowed, reasons = dispatch_allowed(
        "T-01", blockers=blockers, problem_id="P-1", lane="reverify"
    )
    assert allowed is False
    assert any("P-2" in item for item in reasons)

    allowed, reasons = dispatch_allowed("T-01", blockers=blockers[:1], problem_id="P-1", lane="reverify")
    assert allowed is True
    assert reasons == []


def test_human_pause_is_never_bypassed_by_repair_lane() -> None:
    allowed, reasons = dispatch_allowed(
        "T-01",
        blockers=[BlockerView(task_code="T-01", owner_kind="problem", owner_id="P-1")],
        manual_paused=True,
        problem_id="P-1",
        lane="repair",
    )
    assert allowed is False
    assert "human_paused" in reasons


def test_other_problem_still_blocks_after_one_is_released() -> None:
    allowed, reasons = dispatch_allowed(
        "T-01",
        blockers=[BlockerView(task_code="T-01", owner_kind="problem", owner_id="P-2")],
        problem_id="P-1",
        lane="repair",
    )
    assert allowed is False
    assert reasons == ["problem:P-2"]


def test_stale_to_ready_requires_dependencies_blockers_budget_and_authorization() -> None:
    allowed, reasons = stale_to_ready_guard(
        dependencies_done=False,
        blockers=[BlockerView(task_code="T-01", owner_kind="problem", owner_id="P-1")],
        locked=True,
        budget_exhausted=True,
        authorization_valid=False,
        manual_paused=True,
        task_code="T-01",
    )
    assert allowed is False
    assert {
        "dependencies_not_done",
        "task_locked",
        "budget_exhausted",
        "authorization_missing",
        "human_paused",
    } <= set(reasons)


def test_stale_to_ready_legal_only_when_all_guards_pass() -> None:
    allowed, reasons = stale_to_ready_guard(dependencies_done=True, task_code="T-01")
    assert allowed is True
    assert reasons == []