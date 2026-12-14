from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.workflow.automation import AutomationError, ProjectAutomation, automation_wait_state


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


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


def _waiting_automation(tmp_path):
    run = SimpleNamespace(
        id="run-rework-query",
        project_id="project",
        artifacts={"automation": {"status": "preparing"}, "plan": {}},
        approved_baseline_hashes={},
        tasks={"T01": {"state": "pending", "assignment": {"assignee_bot_id": "bot"}, "card": {}}},
        paused=False,
        status="running",
        gates=[],
    )
    bench = SimpleNamespace(
        runs={},
        data_dir=tmp_path,
        db_path=tmp_path / "bench.db",
        projects={"project": {"directory": str(tmp_path)}},
        db_session=lambda: _Session(),
        emit=Mock(),
        _persist_snapshot=Mock(),
        prepare_automation_environment=AsyncMock(),
        _ensure_run_repo=Mock(return_value=tmp_path),
        _auto_assign_task=AsyncMock(),
        schedule_once=AsyncMock(return_value=True),
        accept=AsyncMock(),
    )
    automation = ProjectAutomation(bench)
    automation.check = Mock()
    automation._wait_unpaused = AsyncMock()
    automation.leases[run.id] = {}
    return automation, run, bench


async def test_legacy_missing_rework_table_is_empty_waiting_set(tmp_path, monkeypatch):
    automation, run, _bench = _waiting_automation(tmp_path)
    monkeypatch.setattr(
        "app.workflow.rework.repository.ProblemRepository.list",
        AsyncMock(side_effect=OperationalError("no such table: defects", {}, None)),
    )
    assert await automation._rework_waiting(run) == {"problems": []}


async def test_rework_list_error_is_not_treated_as_empty(tmp_path, monkeypatch):
    automation, run, _bench = _waiting_automation(tmp_path)
    monkeypatch.setattr(
        "app.workflow.rework.repository.ProblemRepository.list",
        AsyncMock(side_effect=RuntimeError("database is locked")),
    )
    with pytest.raises(AutomationError, match="返工问题查询失败"):
        await automation._rework_waiting(run)


async def test_rework_list_error_stops_drive_before_accept(tmp_path, monkeypatch):
    automation, run, bench = _waiting_automation(tmp_path)
    monkeypatch.setattr(
        "app.workflow.rework.repository.ProblemRepository.list",
        AsyncMock(side_effect=RuntimeError("database is locked")),
    )
    monkeypatch.setattr("app.workflow.automation.freeze_bot_pins", AsyncMock())
    monkeypatch.setattr("app.workflow.rework.task_revision.stage_revision_batch", AsyncMock())
    await automation._drive(run)
    assert automation.state(run)["status"] == "blocked"
    assert "返工问题查询失败" in automation.state(run)["error"]
    bench.schedule_once.assert_called()
    bench.accept.assert_not_called()
