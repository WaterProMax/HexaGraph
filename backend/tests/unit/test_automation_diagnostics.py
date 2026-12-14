from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.workflow.automation import ProjectAutomation


@pytest.mark.parametrize("unwritable_log", [False, True])
async def test_assignment_failure_is_redacted_and_releases_authorization(tmp_path, caplog, unwritable_log):
    secret = "private-diagnostic-test-value"
    (tmp_path / ".env").write_text(f"API_KEY={secret}\n", encoding="utf-8")
    run = SimpleNamespace(
        id="diagnostic-run", project_id="project",
        tasks={"W2-09": {"state": "pending", "assignment": {}}},
        artifacts={"automation": {"status": "preparing"}},
    )
    bench = SimpleNamespace(
        runs={}, data_dir=tmp_path,
        projects={"project": {"directory": str(tmp_path)}},
        prepare_automation_environment=AsyncMock(),
        _ensure_run_repo=Mock(return_value=tmp_path),
        _auto_assign_task=AsyncMock(side_effect=RuntimeError(f"assignment failed: {secret}")),
        emit=Mock(), _persist_snapshot=Mock(),
    )
    if unwritable_log:
        (tmp_path / "diagnostics").write_text("occupied", encoding="utf-8")
    automation = ProjectAutomation(bench)
    automation.check = Mock()
    automation.leases[run.id] = {}

    await automation._drive(run)

    state = automation.state(run)
    assert state["status"] == "blocked"
    assert state["phase"] == "assigning_bots"
    assert state["task_code"] == "W2-09"
    assert state["error_type"] == "RuntimeError"
    assert not automation.leases
    assert "Traceback" in caplog.text
    assert "[REDACTED]" in caplog.text
    assert secret not in caplog.text
    if not unwritable_log:
        log = (tmp_path / "diagnostics" / f"automation-{run.id}.log").read_text(encoding="utf-8")
        assert "assignment failed: [REDACTED]" in log
        assert secret not in log
