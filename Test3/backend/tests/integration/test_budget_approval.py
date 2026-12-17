"""Budget approval persists without starting, replaying or crediting work."""
import copy

import pytest
from httpx import ASGITransport, AsyncClient

from app.execution.baseline import hash_artifact
from app.main import create_app
from app.services.runtime import Workbench
from tests.e2e.test_project_automation import body, setup


@pytest.fixture
async def budget_env(tmp_path):
    bench, run, project, gate, provider = await setup(tmp_path)
    await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
    run.limits["orchestrator"]["run_token_budget"] = 20_000_000
    run.tokens_used = 20_250_105
    run.paused = True
    run.artifacts["automation"] = {"status": "blocked", "error": "budget exhausted"}
    run.tasks["T01"].update(state="needs_human", tokens_used=3_100_000,
                             attempt_history=[{"attempt_id": "preserve-history", "status": "finished_failed"}])
    bench._persist_snapshot(run)
    app = create_app()
    app.state.workbench = bench
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield bench, run, gate, client
    await bench.close()


def approval(run, **changes):
    return {"request_id": "approval-test-1", "plan_hash": hash_artifact(run.artifacts["plan"]),
            "expected_revision": run.revision, "expected_run_limit": 20_000_000,
            "additional_run_tokens": 5_000_000, "additional_task_tokens": {"T01": 1_500_000},
            "reason": "Reviewed current usage and remaining work", "confirm_budget_increase": True, **changes}


async def test_owner_approval_persists_and_replay_cannot_double_credit(budget_env, monkeypatch):
    bench, run, gate, client = budget_env
    history, baseline, tasks = copy.deepcopy(run.tasks["T01"]["attempt_history"]), copy.deepcopy(run.approved_baseline_hashes), copy.deepcopy(run.tasks)
    payload = approval(run)
    async def forbidden_start(*args, **kwargs):
        pytest.fail("budget approval must not start execution")
    monkeypatch.setattr(bench.automation, "start", forbidden_start)
    for _ in range(2):
        response = await client.post(f"/api/runs/{run.id}/budget/approvals", headers={"X-Actor": "owner"}, json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["executed"] is False
    assert run.limits["orchestrator"]["run_token_budget"] == 25_000_000
    assert bench.task_token_limit(run, run.tasks["T01"]) == 4_500_000
    assert run.tokens_used == 20_250_105 and run.paused
    assert run.tasks == tasks and run.tasks["T01"]["attempt_history"] == history
    assert run.approved_baseline_hashes == baseline
    assert len(run.artifacts["budget_approvals"]) == len(run.artifacts["task_budget_extensions"]) == 1
    assert not bench.automation.tasks and not bench.automation.leases
    view = (await client.get(f"/api/runs/{run.id}")).json()
    assert view["budget_approvals"][0]["actor_kind"] == "human"
    assert view["task_budget_usage"][0]["effective_limit"] == 4_500_000
    await bench.close()
    restored = Workbench(bench.gateway, bench.registry, bench.data_dir, projects_root=bench.projects_root, project_auto_push=False)
    try:
        current = restored.runs[run.id]
        assert current.limits["orchestrator"]["run_token_budget"] == 25_000_000
        assert restored.task_token_limit(current, current.tasks["T01"]) == 4_500_000
        assert current.tokens_used == 20_250_105 and len(current.artifacts["budget_approvals"]) == 1
        assert not restored.automation.tasks
    finally:
        await restored.close()


@pytest.mark.parametrize("changes,status", [
    ({"additional_run_tokens": -1}, 422), ({"additional_run_tokens": 1.5}, 422),
    ({"additional_task_tokens": {"T01": True}}, 422),
    ({"expected_revision": -1}, 409), ({"expected_run_limit": 19_000_000}, 409),
    ({"plan_hash": "0" * 64}, 409), ({"additional_run_tokens": 100_000}, 409),
    ({"additional_task_tokens": {"unknown": 1}}, 409),
    ({"additional_task_tokens": {"T01": 1}}, 409),
    ({"additional_run_tokens": 0, "additional_task_tokens": {}}, 409),
])
async def test_invalid_or_insufficient_approval_does_not_mutate(budget_env, changes, status):
    _bench, run, _gate, client = budget_env
    before = (copy.deepcopy(run.artifacts), copy.deepcopy(run.limits), run.revision)
    response = await client.post(f"/api/runs/{run.id}/budget/approvals", headers={"X-Actor": "owner"}, json=approval(run, **changes))
    assert response.status_code == status, response.text
    assert (run.artifacts, run.limits, run.revision) == before


@pytest.mark.parametrize("headers,changes", [({}, {}), ({"X-Actor": "reviewer"}, {}),
    ({"X-Actor": "owner", "X-Bot-Id": "bot"}, {}), ({"X-Actor": "owner", "Origin": "https://evil.example"}, {}),
    ({"X-Actor": "owner"}, {"confirm_budget_increase": False})])
async def test_budget_is_explicit_local_owner_action(budget_env, headers, changes):
    _bench, run, _gate, client = budget_env
    response = await client.post(f"/api/runs/{run.id}/budget/approvals", headers=headers, json=approval(run, **changes))
    assert response.status_code == 403
    assert not run.artifacts.get("budget_approvals")


async def test_completed_and_executing_tasks_cannot_be_extended(budget_env):
    _bench, run, _gate, client = budget_env
    for state in ("done", "running", "verifying"):
        run.tasks["T01"]["state"] = state
        response = await client.post(f"/api/runs/{run.id}/budget/approvals", headers={"X-Actor": "owner"}, json=approval(run))
        assert response.status_code == 409
    assert not run.artifacts.get("budget_approvals")


async def test_task_only_approval_then_page_start_uses_new_cap(budget_env, monkeypatch):
    bench, run, gate, client = budget_env
    run.tokens_used = 1_000_000
    run.tasks["T01"].update(state="ready", tokens_used=2_100_000)
    payload = approval(run, additional_run_tokens=0, additional_task_tokens={"T01": 1_500_000})
    response = await client.post(f"/api/runs/{run.id}/budget/approvals", headers={"X-Actor": "owner"}, json=payload)
    assert response.status_code == 200, response.text
    assert run.limits["orchestrator"]["run_token_budget"] == 20_000_000
    async def no_execution(_run):
        return
    monkeypatch.setattr(bench.automation, "_drive", no_execution)
    response = await client.post(f"/api/runs/{run.id}/automation/start", json=body(run, gate))
    assert response.status_code == 200, response.text
    await bench.automation.tasks[run.id]
    assert len(run.artifacts["task_budget_extensions"]) == 1


async def test_unlimited_execution_resumes_over_old_caps_without_credit(budget_env, monkeypatch):
    bench, run, gate, client = budget_env
    run.unlimited_project_tokens = True
    task = run.tasks["T01"]
    view = (await client.get(f"/api/runs/{run.id}")).json()
    assert view["execution_budget"] == {"used": 20_250_105, "limit": 0}
    assert view["task_budget_usage"][0]["effective_limit"] == 0
    assert not bench._task_over_budget(run, task)
    assert not bench.budget(run)["exceeded"]

    async def no_execution(_run):
        return

    monkeypatch.setattr(bench.automation, "_drive", no_execution)
    response = await client.post(f"/api/runs/{run.id}/automation/start", json={
        **body(run, gate), "resume_failed_tasks": True, "reconcile_obsolete_attempts": True,
    })
    assert response.status_code == 200, response.text
    await bench.automation.tasks[run.id]
    assert run.tokens_used == 20_250_105 and task["tokens_used"] == 3_100_000
    assert task["attempt_history"][0]["attempt_id"] == "preserve-history"
    assert run.limits["orchestrator"]["run_token_budget"] == 20_000_000
    assert not run.artifacts.get("task_budget_extensions")


async def test_approval_reason_is_optional_and_gets_an_audit_default(budget_env):
    _bench, run, _gate, client = budget_env
    payload = approval(run)
    payload.pop("reason")
    response = await client.post(f"/api/runs/{run.id}/budget/approvals", headers={"X-Actor": "owner"}, json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["approval"]["reason"] == "人工确认追加额度"


async def test_budget_wait_ends_instead_of_leaving_a_worker_paused(budget_env):
    bench, run, _gate, _client = budget_env
    from app.workflow.automation import AutomationError
    with pytest.raises(AutomationError, match="运行总模型预算已耗尽"):
        await bench.automation._wait_unpaused(run, "executing")


async def test_failed_persistence_rolls_back_approval(budget_env, monkeypatch):
    _bench, run, _gate, client = budget_env
    before = (copy.deepcopy(run.artifacts), copy.deepcopy(run.limits), run.revision)
    def fail(_run):
        raise OSError("disk unavailable")
    monkeypatch.setattr(_bench, "_persist_snapshot", fail)
    with pytest.raises(OSError, match="disk unavailable"):
        await client.post(f"/api/runs/{run.id}/budget/approvals", headers={"X-Actor": "owner"}, json=approval(run))
    assert (run.artifacts, run.limits, run.revision) == before
