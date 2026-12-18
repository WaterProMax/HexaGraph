import asyncio
import copy

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.execution.baseline import hash_artifact
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.schemas.docs import SpecDoc
from app.schemas.rework import DecisionSubmit, ProblemCreate
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.rework.decision_queue import ReworkDecisionQueue, queue_for
from app.workflow.rework.plan_repair import repair_plan_dependencies
from app.workflow.rework.service import ReworkService
from tests.unit.test_recovery_plan_dependencies import recovery_design, recovery_graph


@pytest.fixture
async def env(tmp_path):
    bench = Workbench(Gateway(load_models(), ScriptedProvider([])), RoleRegistry(load_roles()), tmp_path,
        execution_policy=ExecutionPolicy(local_execution_authorized=True), project_auto_push=False)
    run = bench.create_run(bench.create_project("queued rework")["id"], "accounting")
    graph, _ = repair_plan_dependencies(recovery_graph(), recovery_design())
    run.artifacts.update(plan=graph.model_dump(), design=recovery_design().model_dump(), spec=SpecDoc(features=[{
        "code":"F1", "kind":"功能", "title":"accounting", "acceptance":["works"], "sources":["S1"], "priority":"P0"}]).model_dump())
    for key in ("SPEC", "DESIGN", "PLAN"):
        bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
    bench._materialize_tasks(run)
    task = run.tasks["CORE"]
    task.update(state="needs_human", tokens_used=123, attempt_history=[{"attempt_id":"preserve"}])
    task["revision_request"] = {"reason":"test scope missing", "patch":{
        "task_code":"CORE", "expected_card_hash":hash_artifact(task["card"]),
        "description":"test real business module", "write_set":[*task["card"]["write_set"], "tests/core.test.js"],
        "acceptance":[{"cmd":["node","--test","tests/core.test.js"],"pass_criteria":"passes","from_criterion":"F1"}]}}
    service = ReworkService(bench)
    response = await service.report(run.id, ProblemCreate(kind="plan_gap", title="CORE test scope", detail="Agent request",
        task_code="CORE", source_refs=[{"kind":"task","id":"CORE"}]), actor="execution")
    pid = response["problem"]["problem_id"]
    await service.submit_diagnosis(pid, {"candidate_kind":"plan_gap", "facts":["test scope missing"],
        "target_candidates":[{"kind":"task","id":"CORE"}]}, actor="planner")
    problem = (await service.get(pid))["problem"]
    body = DecisionSubmit(decision="approve", reason="Agent 修订理由：test scope missing", expected_revision=problem["revision"])
    app = create_app()
    app.state.workbench = bench
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield bench, run, pid, body, client
    await bench.close()


async def test_busy_http_registers_once_then_generates_at_boundary_without_adopting(env):
    bench, run, pid, body, client = env
    original, task = copy.deepcopy(run.artifacts["plan"]), copy.deepcopy(run.tasks["CORE"])
    entered, release = asyncio.Event(), asyncio.Event()
    async def batch():
        async with bench._run_locks.write_scope(run.id):
            run.tasks["FIXTURE"]["state"] = "running"
            entered.set()
            await release.wait()
            run.tasks["FIXTURE"]["state"] = "done"
    writer = asyncio.create_task(batch())
    await entered.wait()
    url = f"/api/problems/{pid}/decisions"
    for _ in range(2):
        response = await asyncio.wait_for(client.post(url, headers={"X-Actor":"owner"}, json=body.model_dump()), 3)
        assert response.status_code == 202, response.text
        assert response.json()["status"] == "waiting" and not response.json()["adopted"]
    queue = queue_for(bench)
    assert len(queue.jobs) == 1
    preview = await ReworkService(bench).preview(pid)
    assert preview["generation_request"]["status"] == "waiting" and preview["candidate"] is None
    release.set()
    await writer
    await asyncio.wait_for(asyncio.gather(*queue.workers.values()), 5)
    preview = await ReworkService(bench).preview(pid)
    assert preview["generation_request"]["status"] == "succeeded"
    assert preview["candidate"]["status"] == "pending"
    assert run.artifacts["plan"] == original and run.tasks["CORE"] == task
    assert not bench.automation.tasks
    assert len((await ReworkService(bench).get(pid))["decisions"]) == 1
    # Simulate a crash after the decision commit but before receipt persistence.
    job = next(iter(queue.jobs.values()))
    job["status"] = "waiting"
    queue.persist(job)
    recovered = ReworkDecisionQueue(bench)
    recovered.recover()
    await asyncio.wait_for(asyncio.gather(*recovered.workers.values()), 5)
    assert next(iter(recovered.jobs.values()))["status"] == "succeeded"
    assert len((await ReworkService(bench).get(pid))["decisions"]) == 1


@pytest.mark.parametrize("change", ["baseline", "problem_revision", "task_card"])
async def test_waiting_request_does_not_silently_rebase(env, change):
    bench, run, pid, body, _client = env
    queue = queue_for(bench)
    async with bench._run_locks.write_scope(run.id):
        result = await queue.enqueue(pid, body, "owner")
        await asyncio.sleep(.01)
        assert queue.jobs[result["request_id"]]["status"] == "waiting"  # No inherited reentrant lock.
        if change == "baseline":
            run.approved_baseline_hashes["PLAN"] = "0" * 64
        elif change == "task_card":
            run.artifacts["plan"]["tasks"][0]["description"] = "new card"
        else:
            from app.workflow.rework.repository import ProblemRepository
            async with bench.db_session() as session:
                await ProblemRepository(session).transition(pid, "request_evidence", expected_revision=body.expected_revision)
                await session.commit()
    await asyncio.wait_for(queue.workers[result["request_id"]], 5)
    assert queue.jobs[result["request_id"]]["status"] == "failed"
    assert not run.artifacts.get("workflow_candidates")


async def test_cancellation_keeps_request_durable_and_recovers(env):
    bench, run, pid, body, _client = env
    queue = queue_for(bench)
    async with bench._run_locks.write_scope(run.id):
        result = await queue.enqueue(pid, body, "owner")
        await asyncio.sleep(.01)
        await queue.close()
    recovered = ReworkDecisionQueue(bench)
    assert recovered.jobs[result["request_id"]]["status"] == "waiting"
    recovered.recover()
    await asyncio.wait_for(recovered.workers[result["request_id"]], 5)
    assert recovered.jobs[result["request_id"]]["status"] == "succeeded"


async def test_failed_enqueue_persistence_cannot_block_scheduler(env, monkeypatch):
    bench, run, pid, body, _client = env
    queue = queue_for(bench)
    def fail(_job):
        raise OSError("disk unavailable")
    monkeypatch.setattr(queue, "persist", fail)
    with pytest.raises(OSError):
        await queue.enqueue(pid, body, "owner")
    assert not queue.has_pending(run.id) and not queue.workers


async def test_scheduler_yields_after_queued_request_instead_of_dispatching_next_batch(env, monkeypatch):
    bench, run, pid, body, _client = env
    calls = []
    queue = queue_for(bench)
    async def fake_execute(_run, code):
        calls.append(code)
        run.tasks[code]["state"] = "done"
        await queue.enqueue(pid, body, "owner")
    monkeypatch.setattr(bench, "execute_task", fake_execute)
    async with bench._run_locks.write_scope(run.id):
        started = await bench._schedule_once_locked(run)
        assert calls == started == ["FIXTURE"]
        assert queue.has_pending(run.id)
    await asyncio.wait_for(asyncio.gather(*queue.workers.values()), 5)
    assert (await ReworkService(bench).preview(pid))["candidate"]["status"] == "pending"
