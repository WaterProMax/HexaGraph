from __future__ import annotations

from pathlib import Path

import pytest

from app.schemas.rework import CommandReceipt, ProblemRecord, ReworkExecution
from app.workflow.rework.repository import (
    ActiveExecutionExists,
    ExecutionRepository,
    ProblemNotFound,
    ProblemRepository,
    ReceiptRepository,
    RevisionMismatch,
)
from tests.p1_support import make_bench


@pytest.fixture
async def bench(tmp_path: Path):
    bench = make_bench(tmp_path / "repo")
    await bench._ensure_db()
    try:
        yield bench
    finally:
        await bench.close()


def _problem() -> ProblemRecord:
    return ProblemRecord(problem_id="P-1", run_id="R-1", detail="x", workflow_state="reported")


@pytest.mark.asyncio
async def test_problem_roundtrip_and_revision_guard(bench) -> None:
    async with bench.db_session() as session:
        repo = ProblemRepository(session)
        await repo.create(_problem())
        await session.commit()
    async with bench.db_session() as session:
        repo = ProblemRepository(session)
        problem = await repo.get("P-1")
        assert problem.detail == "x"
        moved = await repo.transition("P-1", "start_diagnosis", expected_revision=1)
        assert moved.workflow_state == "diagnosing"
        assert moved.revision == 2
        with pytest.raises(RevisionMismatch):
            await repo.transition("P-1", "diagnosis_accepted", expected_revision=1)
        await session.commit()


@pytest.mark.asyncio
async def test_missing_problem_raises(bench) -> None:
    async with bench.db_session() as session:
        with pytest.raises(ProblemNotFound):
            await ProblemRepository(session).get("nope")


@pytest.mark.asyncio
async def test_only_one_active_execution_per_problem(bench) -> None:
    async with bench.db_session() as session:
        repo = ExecutionRepository(session)
        await repo.add(ReworkExecution(problem_id="P-1", decision_id="D-1"), run_id="R-1")
        with pytest.raises(ActiveExecutionExists):
            await repo.add(ReworkExecution(problem_id="P-1", decision_id="D-2"), run_id="R-1")
        await session.rollback()


@pytest.mark.asyncio
async def test_finished_execution_frees_the_slot(bench) -> None:
    async with bench.db_session() as session:
        repo = ExecutionRepository(session)
        first = await repo.add(ReworkExecution(problem_id="P-1", decision_id="D-1"), run_id="R-1")
        first.status = "succeeded"
        await repo.update(first)
        await session.commit()
    async with bench.db_session() as session:
        second = await ExecutionRepository(session).add(
            ReworkExecution(problem_id="P-1", decision_id="D-2"), run_id="R-1"
        )
        await session.commit()
    assert second.execution_id


@pytest.mark.asyncio
async def test_command_receipt_is_unique_per_key(bench) -> None:
    async with bench.db_session() as session:
        repo = ReceiptRepository(session)
        first = await repo.add(
            CommandReceipt(
                run_id="R-1",
                command_id="rework.execute",
                idempotency_key="k1",
                request_hash="a",
                result={"ok": True},
            )
        )
        await session.commit()
    async with bench.db_session() as session:
        same = await ReceiptRepository(session).find("R-1", "rework.execute", "k1")
    assert same is not None
    assert same.request_hash == "a"
    assert same.receipt_id == first.receipt_id