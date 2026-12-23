from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import TaskCard, TaskGraph
from app.schemas.rework import DecisionSubmit, DiagnosisSubmit, ExecuteSubmit, ProblemCreate
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.rework.repository import BlockerRepository, ExecutionRepository, ProblemRepository
from app.workflow.rework.service import ReworkConflict, ReworkService


def _card() -> TaskCard:
    return TaskCard.model_validate({
        "code": "T-01", "title": "T", "kind": "impl", "module": "M1", "sources": ["F1"],
        "description": "d", "write_set": ["src/t.py"], "outputs": ["src/t.py"],
        "acceptance": [AcceptanceCheck(cmd=["python", "-m", "pytest", "-q"], pass_criteria="ok", from_criterion="F1")],
        "depends_on": [], "points": 2, "priority": "P0", "role": "coder", "budget": Budget(),
    })


@pytest.fixture
async def bench(tmp_path: Path):
    bench = Workbench(
        Gateway(load_models(), ScriptedProvider()),
        RoleRegistry(load_roles()),
        tmp_path,
        execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True),
    )
    await bench._ensure_db()
    try:
        yield bench
    finally:
        await bench.close()


async def _done_run(bench) -> tuple[str, str]:
    project = bench.create_project("execution")
    run = bench.create_run(project["id"], "idea")
    run.artifacts["plan"] = TaskGraph(tasks=[_card()]).model_dump()
    bench._materialize_tasks(run)
    run.tasks["T-01"]["state"] = "done"
    run.tasks["T-01"]["attempt_history"] = [{"attempt_id": "old-attempt", "status": "finished_ok"}]
    service = ReworkService(bench)
    problem = (
        await service.report(
            run.id,
            ProblemCreate(
                kind="implementation_defect",
                detail="x",
                task_code="T-01",
                source_refs=[{"kind": "task", "id": "T-01"}],
                evidence_refs=["file://x"],
                signature="s",
            ),
            actor="reviewer",
        )
    )["problem"]
    await service.submit_diagnosis(
        problem["problem_id"],
        DiagnosisSubmit(
            candidate_kind="implementation_defect",
            target_candidates=[{"kind": "task", "id": "T-01"}],
            facts=["check failed"],
        ).model_dump(),
        actor="reviewer",
    )
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem["problem_id"])
    await service.decide(
        problem["problem_id"],
        DecisionSubmit(
            decision="approve",
            reason="ok",
            expected_revision=current.revision,
            target_refs=[{"kind": "task", "id": "T-01"}],
        ),
        actor="owner",
    )
    return run.id, problem["problem_id"]


@pytest.mark.asyncio
async def test_execute_creates_repair_attempt_and_blocker(bench) -> None:
    run_id, problem_id = await _done_run(bench)
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
        active = await ExecutionRepository(session).active_for(problem_id)
    assert active is None
    result = await ReworkService(bench).execute(
        problem_id,
        ExecuteSubmit(expected_revision=current.revision, idempotency_key="k1"),
        actor="owner",
    )
    assert result["execution"]["status"] == "succeeded"
    task = bench.runs[run_id].tasks["T-01"]
    assert task["attempt"]["purpose"] == "repair"
    assert "rework_purpose" not in task
    assert "rework_context" not in task
    assert "old-attempt" not in result["execution"]["attempt_ids"]
    async with bench.db_session() as session:
        blockers = await BlockerRepository(session).list(run_id)
    assert [item.problem_id for item in blockers] == [problem_id]


@pytest.mark.asyncio
async def test_execute_rejects_unproduced_target(bench) -> None:
    run_id, problem_id = await _done_run(bench)
    bench.runs[run_id].tasks["T-01"]["state"] = "pending"
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
    with pytest.raises(ReworkConflict, match="not produced"):
        await ReworkService(bench).execute(
            problem_id,
            ExecuteSubmit(expected_revision=current.revision, idempotency_key="k2"),
            actor="owner",
        )


@pytest.mark.asyncio
async def test_approved_plan_revision_rechecks_original_gap_via_fresh_attempt(bench) -> None:
    run_id, problem_id = await _done_run(bench)
    run = bench.runs[run_id]
    async with bench.db_session() as session:
        repo = ProblemRepository(session)
        current = await repo.get(problem_id)
        current = await repo.update_fields(problem_id, kind="plan_gap")
        current = await repo.transition(problem_id, "execute_started", expected_revision=current.revision)
        await session.commit()
    candidate_id = "cand-plan-v2"
    run.artifacts.setdefault("workflow_candidates", {})[candidate_id] = {
        "candidate_id": candidate_id, "status": "adopted", "changed_keys": ["PLAN"],
        "rework_problem_id": problem_id, "source_kind": "rework",
    }
    run.artifacts.setdefault("rework_candidate_links", {})[problem_id] = candidate_id
    service = ReworkService(bench)
    results = await service.process_pending_verifications(run, actor="automation")
    assert results and results[0]["status"] in {"resolved", "passed"}
    detail = await service.get(problem_id)
    assert detail["problem"]["workflow_state"] == "resolved"
    assert detail["executions"] == [], "plan gap closure must not fabricate a repair execution"
    assert detail["verifications"][-1]["result"] == "passed"
    assert run.tasks["T-01"]["attempt"]["purpose"] == "reverify"


@pytest.mark.asyncio
async def test_rejecting_problem_releases_only_its_blockers_and_supersedes_own_gate(bench) -> None:
    from app.schemas.rework import DecisionSubmit, TaskBlocker
    from app.storage.models import DefectRow
    run_id, problem_id = await _done_run(bench)
    run = bench.runs[run_id]
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
        await BlockerRepository(session).add(TaskBlocker(
            run_id=run_id, problem_id=problem_id, task_code="T-01",
            owner_kind="problem", owner_id=problem_id, reason="待处理",
        ))
        await session.commit()
    bench.rework_blockers.setdefault(run_id, {}).setdefault("T-01", {})[problem_id] = "待处理"
    gate = bench._gate(run, "重排提案", {"task": "T-01", "problem_id": problem_id})["gate"]
    service = ReworkService(bench)
    rejected = await service.decide(
        problem_id,
        DecisionSubmit(
            decision="reject", reason="误报，保留审计", expected_revision=current.revision,
        ),
        actor="owner",
    )
    assert rejected["problem"]["workflow_state"] == "rejected"
    async with bench.db_session() as session:
        active = await BlockerRepository(session).list(run_id)
        row = await session.get(DefectRow, problem_id)
        verifications = (await service.get(problem_id))["verifications"]
    assert not active
    assert row.workflow_state == "rejected"
    assert row.payload.get("status") == "rejected"
    assert problem_id not in (bench.rework_blockers.get(run_id, {}).get("T-01") or {})
    gate_after = next(item for item in run.gates if item.get("id") == gate["id"])
    assert gate_after["status"] == "superseded"
    assert "superseded_by" in (gate_after.get("decision") or {})
    assert verifications == [], "rejection is not a test pass"
    assert any(event.get("kind") == "rework.projection_reconciled" for event in run.events)


@pytest.mark.asyncio
async def test_successful_repair_requires_fresh_verification_before_resume(bench) -> None:
    run_id, problem_id = await _done_run(bench)
    run = bench.runs[run_id]
    from app.schemas.docs import TaskCard, TaskGraph
    from app.schemas.common import Budget
    downstream = _card().model_copy(update={"code": "T-02", "title": "T2", "depends_on": ["T-01"],
                                            "write_set": ["src/t2.py"], "outputs": ["src/t2.py"]})
    task2 = {
        "id": f"{run.id}:T-02", "code": "T-02", "state": "pending", "revision": 1,
        "card": downstream.model_dump(), "repair_rounds": 0, "signatures": [], "evidence": [],
        "paused": False, "locked_by": "", "tokens_used": 0, "prev_output": "", "review_issues": [],
    }
    run.tasks["T-02"] = task2
    run.artifacts["plan"] = TaskGraph(tasks=[_card(), downstream]).model_dump()
    bench._refresh_ready(run)
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
    service = ReworkService(bench)
    executed = await service.execute(
        problem_id,
        ExecuteSubmit(expected_revision=current.revision, idempotency_key="verify-k1"),
        actor="owner",
    )
    assert executed["execution"]["status"] == "succeeded"
    # Execution success alone is not verification and must not release T-02.
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
        active = await BlockerRepository(session).list(run_id)
    assert current.workflow_state == "fixing"
    assert active, "problem blocker must remain active until independent verification passes"
    assert run.tasks["T-02"]["state"] != "ready"
    assert problem_id in (run.tasks["T-01"].get("rework_blocked_by") or [])

    await service.process_pending_verifications(run, actor="automation")
    async with bench.db_session() as session:
        resolved = await ProblemRepository(session).get(problem_id)
        verifications = (await service.get(problem_id))["verifications"]
        active_after = await BlockerRepository(session).list(run_id)
    assert resolved.workflow_state == "resolved"
    assert verifications and verifications[-1]["result"] == "passed"
    assert verifications[-1]["reviewer_kind"] == "automation"
    assert verifications[-1]["reviewer"] != "owner"
    assert not active_after
    assert run.tasks["T-02"]["state"] == "ready"

    # A second driver pass is idempotent and must not create duplicate evidence.
    await service.process_pending_verifications(run, actor="automation")
    assert len((await service.get(problem_id))["verifications"]) == len(verifications)


@pytest.mark.asyncio
async def test_failed_independent_check_never_releases_blockers(bench, monkeypatch) -> None:
    run_id, problem_id = await _done_run(bench)
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
    service = ReworkService(bench)
    await service.execute(
        problem_id,
        ExecuteSubmit(expected_revision=current.revision, idempotency_key="verify-k2"),
        actor="owner",
    )
    run = bench.runs[run_id]
    async def failed_verify(*_args, **_kwargs):
        return False, "file://failed.log", "acceptance failed"
    monkeypatch.setattr(bench, "_verify_spec_item", failed_verify)
    await service.process_pending_verifications(run, actor="automation")
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
        active = await BlockerRepository(session).list(run_id)
    detail = await service.get(problem_id)
    assert current.workflow_state != "resolved"
    assert active, "failed check must never release the problem blocker"
    assert detail["verifications"][-1]["result"] == "failed"
    assert run.tasks["T-01"].get("rework_blocked_by")


@pytest.mark.asyncio
async def test_failed_verification_can_be_explicitly_retried(bench, monkeypatch) -> None:
    run_id, problem_id = await _done_run(bench)
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
    service = ReworkService(bench)
    await service.execute(
        problem_id,
        ExecuteSubmit(expected_revision=current.revision, idempotency_key="verify-retry"),
        actor="owner",
    )
    run = bench.runs[run_id]
    original = bench._verify_spec_item
    async def failed_verify(*_args, **_kwargs):
        return False, "file://failed.log", "acceptance failed"
    monkeypatch.setattr(bench, "_verify_spec_item", failed_verify)
    await service.process_pending_verifications(run, actor="automation")
    detail = await service.get(problem_id)
    assert detail["problem"]["workflow_state"] == "diagnosing"
    monkeypatch.setattr(bench, "_verify_spec_item", original)
    await service.retry_verification(problem_id, actor="owner")
    await service.process_pending_verifications(run, actor="automation")
    detail = await service.get(problem_id)
    assert detail["problem"]["workflow_state"] == "resolved"
    assert detail["verifications"][-1]["result"] == "passed"


@pytest.mark.asyncio
async def test_release_preserves_other_problem_and_human_pause(bench, tmp_path) -> None:
    from app.schemas.rework import TaskBlocker
    from app.schemas.docs import TaskCard, TaskGraph
    run_id, problem_id = await _done_run(bench)
    run = bench.runs[run_id]
    downstream = _card().model_copy(update={"code": "T-02", "title": "T2", "depends_on": ["T-01"],
                                            "write_set": ["src/t2.py"], "outputs": ["src/t2.py"]})
    run.tasks["T-02"] = {
        "id": f"{run.id}:T-02", "code": "T-02", "state": "pending", "revision": 1,
        "card": downstream.model_dump(), "repair_rounds": 0, "signatures": [], "evidence": [],
        "paused": False, "locked_by": "", "tokens_used": 0, "prev_output": "", "review_issues": [],
    }
    run.artifacts["plan"] = TaskGraph(tasks=[_card(), downstream]).model_dump()
    bench._refresh_ready(run)
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
    service = ReworkService(bench)
    executed = await service.execute(
        problem_id,
        ExecuteSubmit(expected_revision=current.revision, idempotency_key="preserve-k"),
        actor="owner",
    )
    attempt_id = (run.tasks["T-01"].get("attempt") or {}).get("attempt_id")
    async with bench.db_session() as session:
        blockers = BlockerRepository(session)
        await blockers.add(TaskBlocker(
            run_id=run_id, problem_id="other-problem", task_code="T-01",
            owner_kind="problem", owner_id="other-problem", reason="另一个问题仍未解决",
        ))
        await blockers.add(TaskBlocker(
            run_id=run_id, problem_id="", task_code="",
            owner_kind="human", owner_id="owner", reason="人工暂停",
        ))
        await session.commit()
    bench.rework_blockers.setdefault(run_id, {})
    bench.rework_blockers[run_id].setdefault("T-01", {})["other-problem"] = "另一个问题仍未解决"
    bench.rework_blockers[run_id].setdefault("", {})["human:owner"] = "人工暂停"
    bench._refresh_ready(run)
    passed = await service.verify(
        problem_id,
        __import__("app.schemas.rework", fromlist=["VerificationSubmit"]).VerificationSubmit(
            check_id="T-01:acceptance", task_code="T-01", attempt_id=attempt_id,
            input_fingerprint="fp", integration_sha="sha", evidence_refs=["file://passed.log"],
            result="passed", reviewer="automation-independent-checks", reviewer_kind="automation",
        ),
        actor="automation", actor_kind="automation",
    )
    assert passed["problem"]["workflow_state"] == "resolved"
    async with bench.db_session() as session:
        active = await BlockerRepository(session).list(run_id)
    owners = {(item.owner_kind, item.owner_id) for item in active}
    assert ("problem", "other-problem") in owners
    assert ("human", "owner") in owners
    assert ("problem", problem_id) not in owners
    cache = bench.rework_blockers[run_id]
    assert "human:owner" in (cache.get("") or {})
    assert "other-problem" in (cache.get("T-01") or {})
    assert problem_id not in (cache.get("T-01") or {})
    assert run.tasks["T-02"]["state"] != "ready", "human/global pause must still block dispatch"
    assert "other-problem" in (run.tasks["T-01"].get("rework_blocked_by") or [])


@pytest.mark.asyncio
async def test_stale_or_self_review_never_releases(bench) -> None:
    from app.schemas.rework import VerificationSubmit
    run_id, problem_id = await _done_run(bench)
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
    service = ReworkService(bench)
    await service.execute(
        problem_id,
        ExecuteSubmit(expected_revision=current.revision, idempotency_key="stale-k"),
        actor="owner",
    )
    run = bench.runs[run_id]
    task = run.tasks["T-01"]
    attempt_id = task["attempt"]["attempt_id"]
    task["assignment"] = {"assignee_bot_id": "bot-repairer"}
    payload = dict(
        check_id="T-01:acceptance", task_code="T-01", attempt_id=attempt_id,
        input_fingerprint="fp", integration_sha="sha", evidence_refs=["file://passed.log"],
        result="passed",
    )
    with pytest.raises(Exception, match="own verification"):
        await service.verify(
            problem_id, VerificationSubmit(reviewer="bot-repairer", reviewer_kind="bot", **payload),
            actor="bot-repairer", actor_kind="bot",
        )
    run.approved_baseline_hashes = {"PLAN": "new-plan"}
    task["attempt"]["baseline_hashes"] = {"PLAN": "old-plan"}
    with pytest.raises(Exception, match="stale baseline"):
        await service.verify(
            problem_id,
            VerificationSubmit(reviewer="automation-independent-checks", reviewer_kind="automation", **payload),
            actor="automation", actor_kind="automation",
        )
    async with bench.db_session() as session:
        after = await ProblemRepository(session).get(problem_id)
        active = await BlockerRepository(session).list(run_id)
    assert after.workflow_state == "fixing"
    assert active
    assert task.get("rework_blocked_by")


@pytest.mark.asyncio
async def test_restart_after_evidence_before_projection(bench, tmp_path, monkeypatch) -> None:
    from app.schemas.docs import TaskCard, TaskGraph
    run_id, problem_id = await _done_run(bench)
    run = bench.runs[run_id]
    downstream = _card().model_copy(update={"code": "T-02", "title": "T2", "depends_on": ["T-01"],
                                            "write_set": ["src/t2.py"], "outputs": ["src/t2.py"]})
    run.tasks["T-02"] = {
        "id": f"{run.id}:T-02", "code": "T-02", "state": "pending", "revision": 1,
        "card": downstream.model_dump(), "repair_rounds": 0, "signatures": [], "evidence": [],
        "paused": False, "locked_by": "", "tokens_used": 0, "prev_output": "", "review_issues": [],
    }
    run.artifacts["plan"] = TaskGraph(tasks=[_card(), downstream]).model_dump()
    bench._refresh_ready(run)
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
    service = ReworkService(bench)
    await service.execute(
        problem_id,
        ExecuteSubmit(expected_revision=current.revision, idempotency_key="restart-k"),
        actor="owner",
    )
    original_release = service._release_blockers
    async def fail_projection(*_args, **_kwargs):
        raise RuntimeError("projection interrupted after evidence commit")
    monkeypatch.setattr(service, "_release_blockers", fail_projection)
    with pytest.raises(RuntimeError, match="projection interrupted"):
        await service.process_pending_verifications(run, actor="automation")
    async with bench.db_session() as session:
        committed = await ProblemRepository(session).get(problem_id)
        active = await BlockerRepository(session).list(run_id)
    assert committed.workflow_state == "resolved"
    assert not active
    monkeypatch.setattr(service, "_release_blockers", original_release)

    restored = Workbench(
        Gateway(load_models(), ScriptedProvider()),
        RoleRegistry(load_roles()),
        tmp_path,
        execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True),
    )
    await restored._ensure_db()
    try:
        restored.restore_runs()
        from app.workflow.rework.service import recover_rework_state
        await recover_rework_state(restored)
        restored_run = restored.runs[run_id]
        assert restored_run.tasks["T-02"]["state"] == "ready"
        assert restored_run.tasks["T-01"].get("rework_blocked_by") in ([], None)
    finally:
        await restored.close()


@pytest.mark.asyncio
async def test_independent_verification_endpoint_requires_human_and_is_idempotent(bench) -> None:
    from httpx import ASGITransport, AsyncClient
    from app.main import create_app

    run_id, problem_id = await _done_run(bench)
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
    await ReworkService(bench).execute(
        problem_id,
        ExecuteSubmit(expected_revision=current.revision, idempotency_key="endpoint-k"),
        actor="owner",
    )
    app = create_app()
    app.state.workbench = bench
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        missing = await client.post(f"/api/problems/{problem_id}/independent-verification", json={})
        assert missing.status_code == 400
        bot = await client.post(
            f"/api/problems/{problem_id}/independent-verification", json={},
            headers={"X-Bot-Id": "bot-1"},
        )
        assert bot.status_code == 403
        first = await client.post(
            f"/api/problems/{problem_id}/independent-verification", json={},
            headers={"X-Actor": "owner"},
        )
        assert first.status_code == 202, first.text
        assert first.json()["detail"]["problem"]["workflow_state"] == "resolved"
        second = await client.post(
            f"/api/problems/{problem_id}/independent-verification", json={},
            headers={"X-Actor": "owner"},
        )
        assert second.status_code == 202
    detail = await ReworkService(bench).get(problem_id)
    assert len(detail["verifications"]) == 1


@pytest.mark.asyncio
async def test_concurrent_independent_verification_is_idempotent(bench, monkeypatch) -> None:
    import asyncio
    run_id, problem_id = await _done_run(bench)
    async with bench.db_session() as session:
        current = await ProblemRepository(session).get(problem_id)
    service = ReworkService(bench)
    await service.execute(
        problem_id,
        ExecuteSubmit(expected_revision=current.revision, idempotency_key="verify-k3"),
        actor="owner",
    )
    run = bench.runs[run_id]
    calls = 0
    original = bench._verify_spec_item
    async def slow_verify(*args, **kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return await original(*args, **kwargs)
    monkeypatch.setattr(bench, "_verify_spec_item", slow_verify)
    await asyncio.gather(
        service.process_pending_verifications(run, actor="automation"),
        service.process_pending_verifications(run, actor="automation"),
    )
    detail = await service.get(problem_id)
    assert calls <= 2  # target and source groups at most, never duplicate concurrent runs
    assert len([v for v in detail["verifications"] if v["result"] == "passed"]) == 1
    assert detail["problem"]["workflow_state"] == "resolved"