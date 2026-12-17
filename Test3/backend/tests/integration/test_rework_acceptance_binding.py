from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.execution.acceptance import ModuleAcceptanceCreate, list_defects, record_acceptance
from app.schemas.rework import ArtifactRef, ProblemRecord
from app.workflow.rework.repository import ProblemRepository
from tests.p1_support import make_bench

EVIDENCE = "file://logs/rework.log"


@pytest.fixture
async def bench(tmp_path: Path):
    bench = make_bench(tmp_path / "binding")
    await bench._ensure_db()
    try:
        yield bench
    finally:
        await bench.close()


async def _problem(bench, problem_id: str) -> None:
    async with bench.db_session() as session:
        await ProblemRepository(session).create(
            ProblemRecord(
                problem_id=problem_id,
                run_id="R-1",
                project_id="P-1",
                kind="implementation_defect",
                workflow_state="reported",
                detail=problem_id,
                task_code="T-01",
                source_refs=[ArtifactRef(kind="task", id="T-01")],
                evidence_refs=[EVIDENCE],
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_acceptance_without_covers_records_but_does_not_close(bench) -> None:
    await _problem(bench, "D-1")
    await _problem(bench, "D-2")
    run = SimpleNamespace(
        id="R-1",
        tasks={"T-01": {"state": "done", "evidence": [{"path": EVIDENCE}]}},
    )
    async with bench.db_session() as session:
        acceptance, _ = await record_acceptance(
            session,
            run,
            ModuleAcceptanceCreate(
                module_id="M1",
                task_codes=["T-01"],
                status="accepted",
                evidence_uris=[EVIDENCE],
                reviewer="owner",
            ),
            actor="owner",
        )
        await session.commit()
        assert acceptance.status == "accepted"
        defects = await list_defects(session, "R-1")
    assert {item.defect_id: item.status for item in defects} == {"D-1": "open", "D-2": "open"}


@pytest.mark.asyncio
async def test_acceptance_covers_only_the_named_problem(bench) -> None:
    await _problem(bench, "D-1")
    await _problem(bench, "D-2")
    run = SimpleNamespace(
        id="R-1",
        tasks={"T-01": {"state": "done", "evidence": [{"path": EVIDENCE}]}},
    )
    async with bench.db_session() as session:
        await record_acceptance(
            session,
            run,
            ModuleAcceptanceCreate(
                module_id="M1",
                task_codes=["T-01"],
                status="accepted",
                evidence_uris=[EVIDENCE],
                reviewer="owner",
                covers=["D-1"],
            ),
            actor="owner",
        )
        await session.commit()
        defects = await list_defects(session, "R-1")
    assert {item.defect_id: item.status for item in defects} == {"D-1": "resolved", "D-2": "open"}