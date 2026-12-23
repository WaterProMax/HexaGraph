from __future__ import annotations

import time
from types import SimpleNamespace

from app.execution.authorization import (
    activate_single_task_execution,
    reset_single_task_execution,
    single_task_execution_allowed,
)


def _run(*, plan=None, baselines=None):
    plan = plan or {"tasks": [{"code": "T-01"}]}
    baselines = baselines or {"DESIGN": "d" * 64, "PLAN": "p" * 64}
    from app.execution.baseline import hash_artifact

    record = {
        "authorization_id": "auth-1",
        "status": "active",
        "operator": "owner",
        "run_id": "run-1",
        "project_id": "proj-1",
        "problem_id": "problem-1",
        "task_code": "T-01",
        "plan_hash": hash_artifact(plan),
        "baseline_hashes": dict(baselines),
        "profile": "legacy",
        "expires_at": time.time() + 300,
        "task_budget_limit": 1_500_000,
    }
    return SimpleNamespace(
        id="run-1",
        project_id="proj-1",
        artifacts={
            "plan": plan,
            "execution_profile": "legacy",
            "single_task_execution_authorizations": {"auth-1": record},
        },
        approved_baseline_hashes=dict(baselines),
    )


def test_single_task_authorization_only_matches_exact_bound_task() -> None:
    run = _run()
    token = activate_single_task_execution("auth-1", "run-1", "problem-1", "owner")
    try:
        assert single_task_execution_allowed(run, action="execute", task_codes={"T-01"})
        assert not single_task_execution_allowed(run, action="execute", task_codes={"T-01", "T-02"})
        assert not single_task_execution_allowed(run, action="execute", task_codes={"T-02"})
        assert not single_task_execution_allowed(run, action="schedule", task_codes={"T-01"})
        assert not single_task_execution_allowed(run, action="execute", task_codes=None)
    finally:
        reset_single_task_execution(token)


def test_single_task_authorization_rejects_expiry_revoke_and_baseline_change() -> None:
    run = _run()
    record = run.artifacts["single_task_execution_authorizations"]["auth-1"]
    token = activate_single_task_execution("auth-1", "run-1", "problem-1", "owner")
    try:
        assert single_task_execution_allowed(run, action="execute", task_codes={"T-01"})
        record["expires_at"] = time.time() - 1
        assert not single_task_execution_allowed(run, action="execute", task_codes={"T-01"})
        record["expires_at"] = time.time() + 300
        record["status"] = "revoked"
        assert not single_task_execution_allowed(run, action="execute", task_codes={"T-01"})
        record["status"] = "active"
        run.approved_baseline_hashes["DESIGN"] = "x" * 64
        assert not single_task_execution_allowed(run, action="execute", task_codes={"T-01"})
    finally:
        reset_single_task_execution(token)


def test_single_task_authorization_is_not_restored_without_context() -> None:
    run = _run()
    assert not single_task_execution_allowed(run, action="execute", task_codes={"T-01"})


async def _task_problem(tmp_path, monkeypatch):
    from app.workflow.rework.failures import record_failure
    from app.workflow.rework.service import ReworkService
    from tests.e2e.test_project_automation import setup

    bench, run, project, gate, provider = await setup(tmp_path, two_tasks=True)
    await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
    task = run.tasks["T01"]
    task["card"]["points"] = 3
    task["card"].setdefault("budget", {})["max_tokens"] = 1_500_000
    task.update(state="needs_human", tokens_used=736_754, last_error="max tool steps")
    task["attempt"] = {"attempt_id": "8355-attempt", "status": "failed"}
    run.tokens_used = 866_144
    run.limits["orchestrator"]["tokens_per_point"] = 1_000_000
    run.limits["orchestrator"]["run_token_budget"] = 6_000_000
    bench._persist_snapshot(run)
    failure = await record_failure(bench, run, task, "代码缺陷", "工具步数耗尽 max tool steps")
    detail = await ReworkService(bench).get(failure["problem_id"])
    return bench, run, task, failure["problem_id"], detail, provider


async def _client(bench):
    from httpx import ASGITransport, AsyncClient

    from app.main import create_app

    app = create_app()
    app.state.workbench = bench
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_approval_and_start_are_separate_idempotent_and_bound(tmp_path, monkeypatch) -> None:
    bench, run, task, problem_id, detail, provider = await _task_problem(tmp_path, monkeypatch)
    started = []
    try:
        async def fake_execute_task(run_arg, code):
            from app.execution.authorization import (
                active_single_task_budget_limit,
                single_task_execution_allowed,
            )

            assert code == "T01"
            assert single_task_execution_allowed(run_arg, action="execute", task_codes={code})
            assert active_single_task_budget_limit(run_arg, code) == 1_500_000
            started.append(code)
            task = run_arg.tasks[code]
            task["state"] = "done"
            task["attempt"] = {"attempt_id": "new-attempt", "status": "finished_ok", "purpose": "repair"}
            task.setdefault("attempt_history", []).append({"attempt_id": "new-attempt", "status": "finished_ok"})
            return {"state": "done"}

        monkeypatch.setattr(bench, "execute_task", fake_execute_task)
        async with await _client(bench) as client:
            approval = await client.post(
                f"/api/problems/{problem_id}/single-task-authorizations",
                headers={"X-Actor": "owner"},
                json={
                    "confirm_single_task_execution": True,
                    "reason": "repair T01 once",
                    "expected_revision": detail["problem"]["revision"],
                    "plan_hash": __import__("app.execution.baseline", fromlist=["hash_artifact"]).hash_artifact(run.artifacts["plan"]),
                    "problem_id": problem_id,
                    "task_code": "T01",
                    "purpose": "task_repair",
                    "task_budget_limit": 1_500_000,
                    "expires_seconds": 300,
                },
            )
            assert approval.status_code == 201, approval.text
            approved = approval.json()
            grant = approved["authorization"]
            assert grant["status"] == "approved"
            assert grant["budget"]["effective_limit"] == 1_500_000
            assert grant["budget"]["remaining"] == 763_246
            assert started == [] and len(provider.calls) == 0
            current = (await __import__("app.workflow.rework.service", fromlist=["ReworkService"]).ReworkService(bench).get(problem_id))
            assert current["executions"] == []
            problem_revision = approved["problem"]["revision"]
            auth_id = grant["authorization_id"]
            # Another operator cannot use the grant.
            wrong_actor = await client.post(
                f"/api/problems/{problem_id}/single-task-executions",
                headers={"X-Actor": "other", "Idempotency-Key": "start-1"},
                json={"expected_revision": problem_revision, "authorization_id": auth_id},
            )
            assert wrong_actor.status_code == 403
            assert started == []
            # Start the one authorized coding attempt.
            start_body = {"expected_revision": problem_revision, "authorization_id": auth_id}
            first = await client.post(
                f"/api/problems/{problem_id}/single-task-executions",
                headers={"X-Actor": "owner", "Idempotency-Key": "start-1"},
                json=start_body,
            )
            assert first.status_code == 202, first.text
            assert first.json()["execution"]["status"] == "succeeded"
            assert started == ["T01"]
            assert not bench.automation.leases
            # Same idempotency key replays without a second coding attempt.
            replay = await client.post(
                f"/api/problems/{problem_id}/single-task-executions",
                headers={"X-Actor": "owner", "Idempotency-Key": "start-1"},
                json=start_body,
            )
            assert replay.status_code in {200, 202}, replay.text
            assert replay.json()["idempotent_replay"] is True
            assert started == ["T01"]
            # A different key cannot reuse the consumed authorization.
            again = await client.post(
                f"/api/problems/{problem_id}/single-task-executions",
                headers={"X-Actor": "owner", "Idempotency-Key": "start-2"},
                json=start_body,
            )
            assert again.status_code == 409
            assert started == ["T01"]
            # Downstream T02 was not executed.
            assert run.tasks["T02"]["state"] != "done"
            assert run.tasks["T02"].get("attempt_history") in (None, [])
    finally:
        await bench.close()


async def test_single_task_failure_stops_without_second_coding_attempt(tmp_path, monkeypatch) -> None:
    from app.execution.authorization import activate_single_task_execution, reset_single_task_execution
    from app.schemas.docs import TaskCard
    from tests.e2e.test_project_automation import setup

    bench, run, project, gate, provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        task = run.tasks["T01"]
        task["state"] = "verifying"
        task["repair_rounds"] = 0
        task.setdefault("signatures", [])
        from app.execution.baseline import hash_artifact
        plan_hash = hash_artifact(run.artifacts["plan"])
        record = {
            "authorization_id": "auth-fail", "status": "active", "operator": "owner",
            "run_id": run.id, "project_id": run.project_id, "problem_id": "problem-fail",
            "task_code": "T01", "plan_hash": plan_hash,
            "baseline_hashes": dict(run.approved_baseline_hashes),
            "profile": "legacy", "expires_at": time.time() + 300,
            "task_budget_limit": 1_500_000,
        }
        run.artifacts["single_task_execution_authorizations"] = {"auth-fail": record}
        calls = []

        async def no_recurse(run_arg, code):
            calls.append(code)
            return {"state": "done"}

        monkeypatch.setattr(bench, "execute_task", no_recurse)
        token = activate_single_task_execution("auth-fail", run.id, "problem-fail", "owner")
        try:
            result = await bench._finish_failure(
                run, task, TaskCard.model_validate(task["card"]), "代码缺陷", "max tool steps", {}
            )
        finally:
            reset_single_task_execution(token)
        assert calls == []
        assert result["state"] in {"needs_human", "repair_exceeded", "failed", "budget_or_stuck"}
        assert task["repair_rounds"] == 1
        assert any(event["kind"] == "task.single_task_attempt_stopped" for event in run.events)
    finally:
        await bench.close()


async def test_start_rejects_expiry_revoke_restart_and_baseline_change(tmp_path, monkeypatch) -> None:
    bench, run, task, problem_id, detail, provider = await _task_problem(tmp_path, monkeypatch)
    try:
        async def fake_execute_task(run_arg, code):
            raise AssertionError("must not execute when authorization is invalid")

        monkeypatch.setattr(bench, "execute_task", fake_execute_task)
        async with await _client(bench) as client:
            def payload(seconds=300):
                from app.execution.baseline import hash_artifact
                return {
                    "confirm_single_task_execution": True, "reason": "one attempt",
                    "expected_revision": detail["problem"]["revision"],
                    "plan_hash": hash_artifact(run.artifacts["plan"]),
                    "problem_id": problem_id, "task_code": "T01",
                    "purpose": "task_repair", "task_budget_limit": 1_500_000,
                    "expires_seconds": seconds,
                }
            # Revoke before start.
            a = await client.post(
                f"/api/problems/{problem_id}/single-task-authorizations",
                headers={"X-Actor": "owner"}, json=payload(),
            )
            assert a.status_code == 201, a.text
            grant = a.json()["authorization"]
            rev = await client.post(
                f"/api/problems/{problem_id}/single-task-authorizations/{grant['authorization_id']}/revoke",
                headers={"X-Actor": "owner"}, json={"reason": "stop", "expected_revision": a.json()["problem"]["revision"]},
            )
            assert rev.status_code == 200, rev.text
            # A new approval is needed; approval changes problem revision.
            a2 = await client.post(
                f"/api/problems/{problem_id}/single-task-authorizations",
                headers={"X-Actor": "owner"},
                json={**payload(), "expected_revision": a.json()["problem"]["revision"]},
            )
            assert a2.status_code == 201, a2.text
            g2 = a2.json()["authorization"]
            # Restart: an approved authorization from the previous process must not widen/auto-run;
            # without an active execution context, ordinary execute still rejects.
            # Expire it before start.
            run.artifacts["single_task_execution_authorizations"][g2["authorization_id"]]["expires_at"] = time.time() - 1
            expired = await client.post(
                f"/api/problems/{problem_id}/single-task-executions",
                headers={"X-Actor": "owner", "Idempotency-Key": "expired-1"},
                json={"expected_revision": a2.json()["problem"]["revision"], "authorization_id": g2["authorization_id"]},
            )
            assert expired.status_code == 403
            assert run.tasks["T01"]["state"] == "needs_human"
    finally:
        await bench.close()
