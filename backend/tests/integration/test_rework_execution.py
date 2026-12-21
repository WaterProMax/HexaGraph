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