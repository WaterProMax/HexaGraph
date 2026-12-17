from __future__ import annotations

from pathlib import Path

import pytest

from app.execution.acceptance import _resolve_open_defects, list_defects
from app.storage.models import DefectRow
from app.workflow.rework.repository import ProblemRepository
from tests.p1_support import make_bench


@pytest.fixture
async def bench(tmp_path: Path):
    bench = make_bench(tmp_path / "data")
    await bench._ensure_db()
    try:
        yield bench
    finally:
        await bench.close()


async def _insert_legacy(
    bench, defect_id: str, task_code: str | None, status: str = "open", *, bound: bool = False
) -> None:
    async with bench.db_session() as session:
        payload = {
            "defect_id": defect_id,
            "run_id": "R-legacy",
            "task_code": task_code,
            "module_id": "M1",
            "evidence_uris": ["file://old.log"],
            "status": status,
            "detail": "legacy detail",
        }
        if bound:
            payload.update(
                {
                    "source_refs": [{"kind": "task", "id": str(task_code)}],
                    "source_attempt": "A-1",
                    "baseline_hashes": {"PLAN": "p1"},
                }
            )
        session.add(
            DefectRow(
                defect_id=defect_id,
                run_id="R-legacy",
                task_code=task_code,
                payload=payload,
                workflow_state="resolved" if status == "resolved" else "reported",
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_legacy_row_is_readable_but_marked_unbound(bench) -> None:
    await _insert_legacy(bench, "D-1", "T-01")
    async with bench.db_session() as session:
        problems = await ProblemRepository(session).list("R-legacy")
        legacy = await list_defects(session, "R-legacy")
    assert len(problems) == 1
    assert problems[0].legacy_unbound is True
    assert problems[0].workflow_state == "needs_triage"
    assert legacy[0].defect_id == "D-1"
    assert legacy[0].status == "open"


@pytest.mark.asyncio
async def test_old_resolved_status_is_preserved(bench) -> None:
    await _insert_legacy(bench, "D-2", "T-01", status="resolved")
    async with bench.db_session() as session:
        problems = await ProblemRepository(session).list("R-legacy")
        legacy = await list_defects(session, "R-legacy")
    assert problems[0].workflow_state == "resolved"
    assert legacy[0].status == "resolved"


@pytest.mark.asyncio
async def test_stage_problem_is_not_in_the_legacy_list(bench) -> None:
    await _insert_legacy(bench, "P-stage", None)
    async with bench.db_session() as session:
        problems = await ProblemRepository(session).list("R-legacy")
        legacy = await list_defects(session, "R-legacy")
    assert [item.problem_id for item in problems] == ["P-stage"]
    assert legacy == []


@pytest.mark.asyncio
async def test_acceptance_without_covers_does_not_close_anything(bench) -> None:
    await _insert_legacy(bench, "D-1", "T-01")
    await _insert_legacy(bench, "D-2", "T-01")
    async with bench.db_session() as session:
        await _resolve_open_defects(session, _Run("R-legacy"), ["T-01"], "A-1", covers=set())
        await session.commit()
    async with bench.db_session() as session:
        legacy = await list_defects(session, "R-legacy")
    assert [item.status for item in legacy] == ["open", "open"]


@pytest.mark.asyncio
async def test_legacy_unbound_never_closes_even_with_explicit_cover(bench) -> None:
    await _insert_legacy(bench, "D-1", "T-01")
    async with bench.db_session() as session:
        await _resolve_open_defects(session, _Run("R-legacy"), ["T-01"], "A-1", covers={"D-1"})
        await session.commit()
    async with bench.db_session() as session:
        legacy = await list_defects(session, "R-legacy")
    assert legacy[0].status == "open"


@pytest.mark.asyncio
async def test_acceptance_with_explicit_cover_closes_only_that_problem(bench) -> None:
    await _insert_legacy(bench, "D-1", "T-01", bound=True)
    await _insert_legacy(bench, "D-2", "T-01", bound=True)
    async with bench.db_session() as session:
        await _resolve_open_defects(session, _Run("R-legacy"), ["T-01"], "A-1", covers={"D-1"})
        await session.commit()
    async with bench.db_session() as session:
        legacy = {item.defect_id: item.status for item in await list_defects(session, "R-legacy")}
    assert legacy == {"D-1": "resolved", "D-2": "open"}


class _Run:
    def __init__(self, run_id: str) -> None:
        self.id = run_id
        self.tasks: dict = {}