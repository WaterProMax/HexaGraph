from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.execution.authorization import local_execution_test_authorized
from app.execution.run_profile import PROFILE_LEGACY, run_execution_profile
from app.main import create_app
from app.workflow.rework.repository import BlockerRepository, ProblemRepository
from app.workflow.rework.service import ReworkService
from tests.phase51_support import seed_standard_phase51


@pytest.mark.asyncio
async def test_standard_entry_owner_scoped_reverify_releases_blocker_without_local_preauth(tmp_path: Path):
    seeded = await seed_standard_phase51(tmp_path)
    bench, run, problem_id = seeded["bench"], seeded["run"], seeded["problem_id"]
    app = create_app()
    app.state.workbench = bench
    try:
        # Standard entry: no local_execution_authorized, no simulated executor,
        # no automation lease, legacy profile.
        assert app.state.execution_policy is None
        assert bench.simulated_executor is None
        assert not local_execution_test_authorized(bench)
        assert not bench.automation.leases
        assert run_execution_profile(run) == PROFILE_LEGACY
        assert run.tasks["T01"]["state"] == "done"
        assert run.tasks["T02"]["state"] == "blocked"

        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            pending = await client.post(
                f"/api/problems/{problem_id}/independent-verification", json={},
                headers={"X-Actor": "owner"},
            )
            assert pending.status_code == 202, pending.text
            pending_body = pending.json()
            assert pending_body["requires_authorization"] is True
            scope = pending_body["authorization_scope"]
            assert scope["problem_id"] == problem_id
            assert scope["task_codes"] == ["T01"]
            assert scope["check_ids"] == ["T01:acceptance"]
            assert scope["budget_limit"] > 0
            assert pending_body["detail"]["problem"]["workflow_state"] == "fixing"
            assert pending_body["detail"]["verifications"] == []

            # A plan/task scope mismatch or missing explicit confirmation cannot start.
            wrong_scope = await client.post(
                f"/api/problems/{problem_id}/reverify-authorization",
                json={
                    "confirm_reverify": False, "expected_revision": scope["run_revision"],
                    "plan_hash": scope["plan_hash"], "problem_id": problem_id,
                    "task_codes": scope["task_codes"], "check_ids": scope["check_ids"],
                    "budget_limit": scope["budget_limit"],
                },
                headers={"X-Actor": "owner"},
            )
            assert wrong_scope.status_code == 422, wrong_scope.text
            mismatched = await client.post(
                f"/api/problems/{problem_id}/reverify-authorization",
                json={
                    "confirm_reverify": True, "expected_revision": scope["run_revision"],
                    "plan_hash": scope["plan_hash"], "problem_id": problem_id,
                    "task_codes": ["T01", "T03"], "check_ids": scope["check_ids"],
                    "budget_limit": scope["budget_limit"],
                },
                headers={"X-Actor": "owner"},
            )
            assert mismatched.status_code in {409, 422}, mismatched.text
            bot = await client.post(
                f"/api/problems/{problem_id}/reverify-authorization",
                json={"confirm_reverify": True}, headers={"X-Bot-Id": "bot-1"},
            )
            assert bot.status_code == 403
            assert (await ReworkService(bench).get(problem_id))["verifications"] == []

            confirmed = await client.post(
                f"/api/problems/{problem_id}/reverify-authorization",
                json={
                    "confirm_reverify": True, "expected_revision": scope["run_revision"],
                    "plan_hash": scope["plan_hash"], "problem_id": problem_id,
                    "task_codes": scope["task_codes"], "check_ids": scope["check_ids"],
                    "budget_limit": scope["budget_limit"], "reason": "确认限定范围复验",
                },
                headers={"X-Actor": "owner"},
            )
            assert confirmed.status_code == 202, confirmed.text
            body = confirmed.json()
            assert body["authorization"]["status"] == "consumed"
            assert body["detail"]["problem"]["workflow_state"] == "resolved"
            verification = body["detail"]["verifications"][-1]
            assert verification["result"] == "passed"
            assert verification["reviewer_kind"] == "automation"
            assert verification["task_code"] == "T01"
            assert verification["integration_sha"] == seeded["head"]
            assert verification["evidence_refs"]
            assert body["detail"]["blockers"] == []
            assert run.tasks["T02"]["state"] == "ready"
            assert not run.tasks["T02"].get("rework_blocked_by")
            assert seeded["attempt_ids"][problem_id] == verification["attempt_id"]

            # A second click cannot replay authorization or duplicate evidence.
            replay = await client.post(
                f"/api/problems/{problem_id}/reverify-authorization",
                json={
                    "confirm_reverify": True, "expected_revision": scope["run_revision"],
                    "plan_hash": scope["plan_hash"], "problem_id": problem_id,
                    "task_codes": scope["task_codes"], "check_ids": scope["check_ids"],
                    "budget_limit": scope["budget_limit"],
                },
                headers={"X-Actor": "owner"},
            )
            assert replay.status_code in {409, 422}
            detail = await ReworkService(bench).get(problem_id)
            assert len(detail["verifications"]) == 1
            assert body["authorization"]["authorization_id"] in run.artifacts["reverify_authorizations"]
    finally:
        await bench.close()


@pytest.mark.asyncio
async def test_reverify_resolves_bound_attempt_id_from_attempt_history(tmp_path: Path):
    seeded = await seed_standard_phase51(tmp_path)
    bench, run, problem_id = seeded["bench"], seeded["run"], seeded["problem_id"]
    repair_attempt = seeded["attempt_ids"][problem_id]
    task = run.tasks["T01"]
    newer = {
        "attempt_id": "attempt-T01-newer",
        "purpose": "reverify",
        "status": "finished_ok",
        "baseline_hashes": dict(run.approved_baseline_hashes),
        "integration_ref": "refs/heads/main",
        "integration_head": seeded["head"],
    }
    task["attempt_history"] = [*task.get("attempt_history", []), newer]
    task["attempt"] = newer
    bench._persist_snapshot(run)
    app = create_app()
    app.state.workbench = bench
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            pending = await client.post(
                f"/api/problems/{problem_id}/independent-verification", json={},
                headers={"X-Actor": "owner"},
            )
            assert pending.status_code == 202, pending.text
            scope = pending.json()["authorization_scope"]
            confirmed = await client.post(
                f"/api/problems/{problem_id}/reverify-authorization",
                json={
                    "confirm_reverify": True, "expected_revision": scope["run_revision"],
                    "plan_hash": scope["plan_hash"], "problem_id": problem_id,
                    "task_codes": scope["task_codes"], "check_ids": scope["check_ids"],
                    "budget_limit": scope["budget_limit"],
                },
                headers={"X-Actor": "owner"},
            )
            assert confirmed.status_code == 202, confirmed.text
            body = confirmed.json()
            assert body["detail"]["problem"]["workflow_state"] == "resolved"
            verification = body["detail"]["verifications"][-1]
            assert verification["attempt_id"] == repair_attempt
            assert verification["result"] == "passed"
    finally:
        await bench.close()


@pytest.mark.asyncio
async def test_manual_reverify_only_touches_selected_problem_scope(tmp_path: Path):
    seeded = await seed_standard_phase51(tmp_path, extra_problem=True)
    bench, run = seeded["bench"], seeded["run"]
    problem_a = seeded["problem_id"]
    problem_b = seeded["second_problem_id"]
    app = create_app()
    app.state.workbench = bench
    try:
        service = ReworkService(bench)
        before_b = await service.get(problem_b)
        assert before_b["problem"]["workflow_state"] == "fixing"
        assert before_b["verifications"] == []
        assert before_b["executions"]

        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            pending = await client.post(
                f"/api/problems/{problem_a}/independent-verification", json={},
                headers={"X-Actor": "owner"},
            )
            assert pending.status_code == 202, pending.text
            scope = pending.json()["authorization_scope"]
            assert set(scope["task_codes"]) == {"T01"}
            assert problem_b not in (scope["task_codes"] or [])
            confirmed = await client.post(
                f"/api/problems/{problem_a}/reverify-authorization",
                json={
                    "confirm_reverify": True, "expected_revision": scope["run_revision"],
                    "plan_hash": scope["plan_hash"], "problem_id": problem_a,
                    "task_codes": scope["task_codes"], "check_ids": scope["check_ids"],
                    "budget_limit": scope["budget_limit"],
                },
                headers={"X-Actor": "owner"},
            )
            assert confirmed.status_code == 202, confirmed.text
            assert confirmed.json()["detail"]["problem"]["workflow_state"] == "resolved"

        after_a = await service.get(problem_a)
        after_b = await service.get(problem_b)
        assert after_a["problem"]["workflow_state"] == "resolved"
        assert after_b["problem"]["workflow_state"] == "fixing"
        assert after_b["problem"]["latest_execution_id"] == before_b["problem"]["latest_execution_id"]
        assert after_b["verifications"] == []
        assert after_b["executions"] == before_b["executions"]
        assert run.tasks["T03"]["state"] == "done"
        assert run.tasks["T03"]["tokens_used"] == 777
        assert run.tasks["T03"]["attempt"]["attempt_id"] == seeded["attempt_ids"][problem_b]
        async with bench.db_session() as session:
            active = await BlockerRepository(session).list(run.id)
            problems = {item.problem_id: item.workflow_state for item in await ProblemRepository(session).list(run.id, include_closed=True)}
        assert any(item.problem_id == problem_b for item in active)
        assert not any(item.problem_id == problem_a for item in active)
        assert problems[problem_a] == "resolved"
        assert problems[problem_b] == "fixing"
        assert run.tasks["T02"]["state"] == "ready"
        assert problem_b in run.tasks["T03"].get("rework_blocked_by", [])
    finally:
        await bench.close()


@pytest.mark.asyncio
async def test_scoped_plan_gap_reverify_merges_without_whole_run_automation_lease(tmp_path: Path):
    """A historical run with a stale automation artifact must still let the
    owner-confirmed problem-scoped reverify task merge and pass its check."""
    seeded = await seed_standard_phase51(tmp_path, plan_gap=True)
    bench, run, problem_id = seeded["bench"], seeded["run"], seeded["problem_id"]
    provider = seeded["provider"]
    bench._run_regression = AsyncMock(return_value={"ok": True})
    app = create_app()
    app.state.workbench = bench
    assert run.artifacts.get("automation")
    assert not bench.automation.authorized(run)
    provider.queue = [
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "src/t01.js", "content": "module.exports = 'T01';\n// rechecked\n",
        }}]},
        {"done": True, "summary": "T01 reverify files ready", "files": ["src/t01.js"]},
        {"verdict": "pass", "issues": []},
    ]
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            pending = await client.post(
                f"/api/problems/{problem_id}/independent-verification", json={},
                headers={"X-Actor": "owner"},
            )
            assert pending.status_code == 202, pending.text
            pending_body = pending.json()
            assert pending_body["requires_authorization"] is True
            scope = pending_body["authorization_scope"]
            assert scope["task_codes"] == ["T01"]
            assert scope["latest_execution_id"] == ""

            confirmed = await client.post(
                f"/api/problems/{problem_id}/reverify-authorization",
                json={
                    "confirm_reverify": True, "expected_revision": scope["run_revision"],
                    "plan_hash": scope["plan_hash"], "problem_id": problem_id,
                    "task_codes": scope["task_codes"], "check_ids": scope["check_ids"],
                    "budget_limit": scope["budget_limit"], "reason": "确认计划缺口限定复验",
                },
                headers={"X-Actor": "owner"},
            )
            assert confirmed.status_code == 202, confirmed.text
            body = confirmed.json()
            assert body["authorization"]["status"] == "consumed"
            assert body["authorization"]["result"] == "passed", body
            assert body["detail"]["problem"]["workflow_state"] == "resolved"
            assert body["detail"]["executions"] == []
            verification = body["detail"]["verifications"][-1]
            assert verification["result"] == "passed"
            assert verification["task_code"] == "T01"
            assert body["detail"]["blockers"] == []
            assert run.tasks["T01"]["attempt"]["purpose"] == "reverify"
            assert run.tasks["T01"]["attempt"]["rework_reverify_problem_id"] == problem_id
            assert run.tasks["T02"]["state"] == "ready"
            assert not run.tasks["T02"].get("rework_blocked_by")
    finally:
        await bench.close()
