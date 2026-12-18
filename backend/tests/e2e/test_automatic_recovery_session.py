"""Human recovery creates a new lease; all commands/Git/HTTP are real."""
from __future__ import annotations

import httpx
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.schemas.docs import DesignDoc
from app.schemas.rework import DecisionSubmit
from app.workflow.rework.service import ReworkService
from tests.e2e.test_project_automation import FILES, body, finish, setup


async def test_failed_run_waits_for_human_then_recovers_to_healthy_application(tmp_path):
    bench, run, project, gate, provider = await setup(tmp_path, bad_test=True)
    run.limits["orchestrator"]["max_repair_rounds"] = 1
    app = create_app()
    app.state.workbench = bench
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await client.post(f"/api/runs/{run.id}/automation/start", json=body(run, gate))
            assert first.status_code == 200, first.text
            stopped = await finish(bench, run)
            assert stopped["status"] == "waiting_decision", stopped
            old_tokens = run.tasks["T01"]["tokens_used"]
            old_attempt = run.tasks["T01"]["attempt"]["attempt_id"]
            problems = (await ReworkService(bench).list_for_run(run.id))["items"]
            assert len(problems) == 1
            assert not bench.automation.leases
            # No hidden retries after the failure; the next attempt is supplied
            # only after this fresh human confirmation.
            provider.queue.clear()
            provider.queue.extend([
                {"tool_calls": [{"name": "write_file", "arguments": {"path": path, "content": content}}
                                for path, content in FILES.items()]},
                {"done": True, "summary": "repair service", "files": list(FILES)},
                {"verdict": "pass", "issues": []},
                {"languages": ["JavaScript"], "summary": "Node HTTP", "blockers": [],
                 "config": {"services": [{"name": "web", "runtime": "node", "script": "dev"}]}},
            ])
            resumed = await client.post(f"/api/runs/{run.id}/automation/start", json={
                **body(run, gate), "resume_failed_tasks": True,
            })
            assert resumed.status_code == 200, resumed.text
            completed = await finish(bench, run)
            assert completed["status"] == "completed", (completed, run.tasks)
            assert run.artifacts["recovery_session"]["status"] == "verified"
            assert run.tasks["T01"]["tokens_used"] >= old_tokens
            assert any(a["attempt_id"] == old_attempt for a in run.tasks["T01"]["attempt_history"])
            assert (await ReworkService(bench).get(problems[0]["problem_id"]))["problem"]["workflow_state"] == "resolved"
            url = completed["services"][0]["url"]
            async with httpx.AsyncClient(trust_env=False) as browser:
                response = await browser.get(url)
                assert response.status_code == 200
                assert response.text == "automation-ok"
    finally:
        await bench.close()


async def test_failed_upstream_unblocks_downstream_and_completes_after_recovery(tmp_path):
    bench, run, _project, gate, provider = await setup(tmp_path, bad_test=True, two_tasks=True)
    integration_replies = provider.queue[3:6]
    run.limits["orchestrator"]["max_repair_rounds"] = 1
    app = create_app()
    app.state.workbench = bench
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await client.post(f"/api/runs/{run.id}/automation/start", json=body(run, gate))
            assert first.status_code == 200, first.text
            stopped = await finish(bench, run)
            assert stopped["status"] == "waiting_decision", stopped
            assert run.tasks["T01"]["state"] == "needs_human"
            assert run.tasks["T02"]["state"] == "blocked"
            assert run.tasks["T02"]["blocked_by"] == ["T01"]
            assert not run.tasks["T02"].get("rework_blocked_by")
            assert not run.tasks["T02"].get("paused")
            assert not run.tasks["T02"].get("needs_reconciliation")
            provider.queue.clear()
            provider.queue.extend([
                {"tool_calls": [{"name": "write_file", "arguments": {"path": path, "content": content}}
                                for path, content in FILES.items()]},
                {"done": True, "summary": "repair service", "files": list(FILES)},
                {"verdict": "pass", "issues": []},
                *integration_replies,
                {"languages": ["JavaScript"], "summary": "Node HTTP", "blockers": [],
                 "config": {"services": [{"name": "web", "runtime": "node", "script": "dev"}]}},
            ])
            resumed = await client.post(f"/api/runs/{run.id}/automation/start", json={
                **body(run, gate), "resume_failed_tasks": True,
            })
            assert resumed.status_code == 200, resumed.text
            completed = await finish(bench, run, timeout=180)
            assert completed["status"] == "completed", (completed, run.tasks)
            assert run.tasks["T01"]["state"] == "done"
            assert run.tasks["T02"]["state"] == "done"
            assert run.tasks["T02"].get("blocked_by") == []
            assert run.artifacts["recovery_session"]["status"] == "verified"
            async with httpx.AsyncClient(trust_env=False) as browser:
                assert (await browser.get(completed["services"][0]["url"])).text == "automation-ok"
    finally:
        await bench.close()


async def test_agent_requests_scope_owner_adopts_and_fresh_http_resume_passes_real_checks(tmp_path):
    bench, run, _project, gate, provider = await setup(tmp_path, two_tasks=True)
    integration_replies = provider.queue[3:6]
    run.artifacts["design"] = DesignDoc(modules=[{
        "code": "M1", "name": "HTTP service", "responsibility": "application", "sources": ["F1"],
    }]).model_dump()
    bench._record_approved_baseline(run, "DESIGN", run.artifacts["design"])
    app = create_app()
    app.state.workbench = bench
    test_file = "tests/behavior.test.cjs"
    try:
        provider.queue.clear()
        provider.queue.append({"tool_calls": [{"name": "request_task_revision", "arguments": {
            "reason": "missing behavioral test path", "description": "Build the service and import the real local-check module in a behavioral test",
            "test_file": test_file,
        }}]})
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            started = await client.post(f"/api/runs/{run.id}/automation/start", json=body(run, gate))
            assert started.status_code == 200, started.text
            assert (await finish(bench, run))["status"] == "waiting_decision"
            assert run.tasks["T01"]["state"] == "needs_human"
            old_attempt = run.tasks["T01"]["attempt"]["attempt_id"]
            service = ReworkService(bench)
            problem = (await service.list_for_run(run.id))["items"][0]
            assert problem["kind"] == "plan_gap"
            await service.decide(problem["problem_id"], DecisionSubmit(
                decision="approve", reason="approve explicit test scope", expected_revision=problem["revision"],
            ), actor="owner")
            preview = await service.preview(problem["problem_id"])
            candidate_gate = next(g for g in run.gates if g["id"] == preview["candidate"]["gate_id"])
            pending = await client.post(f"/api/runs/{run.id}/automation/start", json={**body(run, candidate_gate), "resume_failed_tasks": True})
            assert pending.status_code == 409  # Must adopt before local execution.
            adopted = await client.post(f"/api/gates/{candidate_gate['id']}/resolve", json={
                "decision": "approve", "expected_revision": run.revision, "payload": {"reason": "reviewed exact diff"},
            })
            assert adopted.status_code == 200, adopted.text
            assert not bench.automation.leases
            files = {**FILES, test_file: (
                "const {test}=require('node:test'); const assert=require('node:assert/strict');\n"
                "test('actual dependency',()=>assert.equal(require('../packages/local-check')(),true));\n"
            )}
            provider.queue.extend([
                {"tool_calls": [{"name": "write_file", "arguments": {"path": path, "content": content}} for path, content in files.items()]},
                {"done": True, "summary": "service and behavioral test ready", "files": list(files)},
                {"verdict": "pass", "issues": []},
                *integration_replies,
                {"languages": ["JavaScript"], "summary": "Node HTTP", "blockers": [],
                 "config": {"services": [{"name": "web", "runtime": "node", "script": "dev"}]}},
            ])
            resumed = await client.post(f"/api/runs/{run.id}/automation/start", json={**body(run, candidate_gate), "resume_failed_tasks": True})
            assert resumed.status_code == 200, resumed.text
            try:
                # Two tasks plus dependency preparation, regression and app
                # startup involve real Windows processes; allow their full run.
                completed = await finish(bench, run, timeout=180)
            except TimeoutError:
                def awaited(task):
                    chain, current = [], task.get_coro()
                    while current:
                        chain.append(getattr(getattr(current, "cr_code", None), "co_name", type(current).__name__))
                        current = getattr(current, "cr_await", None)
                    return chain
                diagnostic = {"driver": awaited(bench.automation.tasks[run.id]), "state": bench.automation.state(run),
                              "local": [awaited(s.task) for s in bench.local_runner.sessions.values() if s.task]}
                raise AssertionError(diagnostic) from None
            assert completed["status"] == "completed", (completed, run.tasks["T01"].get("last_error"))
            assert (await service.get(problem["problem_id"]))["problem"]["workflow_state"] == "resolved"
            assert any(a["attempt_id"] == old_attempt for a in run.tasks["T01"]["attempt_history"])
            assert run.artifacts["recovery_session"]["status"] == "verified"
            async with httpx.AsyncClient(trust_env=False) as browser:
                assert (await browser.get(completed["services"][0]["url"])).text == "automation-ok"
    finally:
        await bench.close()
