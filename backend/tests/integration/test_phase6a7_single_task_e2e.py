"""Phase 6A.7 isolated single-task closed loop with real tools/workspace and a scripted model."""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from app.main import create_app
from tests.e2e.test_project_automation import FILES
from tests.integration.test_phase6a7_single_task_authorization import _task_problem


async def test_single_task_real_tools_workspace_merges_only_target_and_stops(tmp_path, monkeypatch) -> None:
    bench, run, task, problem_id, detail, provider = await _task_problem(tmp_path, monkeypatch)
    try:
        provider.queue[:] = [
            {"tool_calls": [
                {"name": "write_file", "arguments": {"path": path, "content": content}}
                for path, content in FILES.items()
            ]},
            {"done": True, "summary": "fixed target task", "files": list(FILES)},
            {"verdict": "pass", "issues": []},
        ]
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            from app.execution.baseline import hash_artifact

            approval = await client.post(
                f"/api/problems/{problem_id}/single-task-authorizations",
                headers={"X-Actor": "owner"},
                json={
                    "confirm_single_task_execution": True,
                    "reason": "repair T01 once with real tools",
                    "expected_revision": detail["problem"]["revision"],
                    "plan_hash": hash_artifact(run.artifacts["plan"]),
                    "problem_id": problem_id,
                    "task_code": "T01",
                    "purpose": "task_repair",
                    "task_budget_limit": 1_500_000,
                    "expires_seconds": 300,
                },
            )
            assert approval.status_code == 201, approval.text
            grant = approval.json()["authorization"]
            problem_revision = approval.json()["problem"]["revision"]
            start = await client.post(
                f"/api/problems/{problem_id}/single-task-executions",
                headers={"X-Actor": "owner", "Idempotency-Key": "e2e-single-1"},
                json={"expected_revision": problem_revision, "authorization_id": grant["authorization_id"]},
            )
            assert start.status_code == 202, start.text
            result = start.json()
        assert result["execution"]["status"] == "succeeded", result
        assert result["execution"]["repair_task_codes"] == ["T01"]
        assert run.tasks["T01"]["state"] in {"done", "verifying"}
        new_attempts = [
            item for item in (run.tasks["T01"].get("attempt_history") or [])
            if item.get("attempt_id") != "8355-attempt"
        ]
        assert len(new_attempts) == 1
        assert new_attempts[0]["status"] == "finished_ok"
        assert run.tasks["T02"]["state"] != "done"
        assert not run.tasks["T02"].get("attempt_history")
        assert len(provider.calls) >= 2, "real coder + independent reviewer model calls"
        assert any((ev.get("kind") == "review" and ev.get("summary") == "pass") for ev in run.tasks["T01"].get("evidence", []))
        assert any(ev.get("kind") == "merge" for ev in run.tasks["T01"].get("evidence", []))
        ledger = __import__("json").loads((bench.run_directory(run) / "budget_ledger.json").read_text())
        records = list(ledger["records"].values())
        assert records and all(record["task_code"] == "T01" for record in records)
        assert all(record["status"] == "settled" and record["applied"] for record in records)
        assert sum(int(record["actual_tokens"]) for record in records) == run.tokens_used - 866_144
        assert not bench.automation.leases
    finally:
        await bench.close()


async def test_single_task_review_block_never_merges_or_spawns_second_coder(tmp_path, monkeypatch) -> None:
    bench, run, task, problem_id, detail, provider = await _task_problem(tmp_path, monkeypatch)
    try:
        provider.queue[:] = [
            {"tool_calls": [
                {"name": "write_file", "arguments": {"path": path, "content": content}}
                for path, content in FILES.items()
            ]},
            {"done": True, "summary": "candidate ready for review", "files": list(FILES)},
            {"verdict": "fail", "issues": [{"text": "independent review blocked", "blocking": True, "kind": "缺陷"}]},
        ]
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            from app.execution.baseline import hash_artifact

            approval = await client.post(
                f"/api/problems/{problem_id}/single-task-authorizations",
                headers={"X-Actor": "owner"},
                json={
                    "confirm_single_task_execution": True, "reason": "one reviewed attempt",
                    "expected_revision": detail["problem"]["revision"],
                    "plan_hash": hash_artifact(run.artifacts["plan"]),
                    "problem_id": problem_id, "task_code": "T01",
                    "purpose": "task_repair", "task_budget_limit": 1_500_000,
                    "expires_seconds": 300,
                },
            )
            assert approval.status_code == 201, approval.text
            start = await client.post(
                f"/api/problems/{problem_id}/single-task-executions",
                headers={"X-Actor": "owner", "Idempotency-Key": "e2e-review-block"},
                json={
                    "expected_revision": approval.json()["problem"]["revision"],
                    "authorization_id": approval.json()["authorization"]["authorization_id"],
                },
            )
            assert start.status_code == 202, start.text
            result = start.json()
        assert result["execution"]["status"] == "failed"
        assert run.tasks["T01"]["state"] not in {"done"}
        evidence = run.tasks["T01"].get("evidence") or []
        assert not any(item.get("kind") == "merge" for item in evidence)
        # one coder attempt, independent review, no recursive second coding attempt
        assert len([call for call in provider.calls if call.get("role") == "coder"]) <= 2
        new_attempts = [
            item for item in (run.tasks["T01"].get("attempt_history") or [])
            if item.get("attempt_id") != "8355-attempt"
        ]
        assert len(new_attempts) == 1
        assert run.tasks["T02"]["state"] != "done"
        assert not run.tasks["T02"].get("attempt_history")
        grant = next(iter(run.artifacts["single_task_execution_authorizations"].values()))
        assert grant["status"] == "consumed"
        assert grant["outcome"] == "failed"
        assert not bench.automation.leases
    finally:
        await bench.close()
