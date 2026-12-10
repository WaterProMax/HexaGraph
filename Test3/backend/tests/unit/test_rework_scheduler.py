from __future__ import annotations

from pathlib import Path

import pytest

from app.schemas.rework import TaskBlocker
from app.workflow.rework.repository import BlockerRepository
from tests.p1_support import install_plan, make_bench


@pytest.fixture
async def bench(tmp_path: Path):
    bench = make_bench(tmp_path / "scheduler")
    await bench._ensure_db()
    try:
        yield bench
    finally:
        await bench.close()


async def _run(bench):
    project = bench.create_project("scheduler")
    run = bench.create_run(project["id"], "idea")
    install_plan(bench, run, ["T-01", "T-02"])
    return run


async def _block(bench, run, problem_id: str, code: str) -> None:
    async with bench.db_session() as session:
        await BlockerRepository(session).add(
            TaskBlocker(
                run_id=run.id,
                problem_id=problem_id,
                task_code=code,
                owner_kind="problem",
                owner_id=problem_id,
                reason="rework",
            )
        )
        await session.commit()
    bench.rework_blockers.setdefault(run.id, {}).setdefault(code, {})[problem_id] = "rework"


@pytest.mark.asyncio
async def test_problem_blocker_stops_scheduling_until_released(bench) -> None:
    run = await _run(bench)
    run.tasks["T-02"]["state"] = "done"
    await _block(bench, run, "P-1", "T-01")
    bench._refresh_ready(run)
    assert run.tasks["T-01"]["state"] == "blocked"
    assert run.tasks["T-01"]["rework_blocked_by"] == ["P-1"]
    assert "T-01" not in await bench.schedule_once(run)
    bench.rework_blockers[run.id]["T-01"].pop("P-1")
    bench._refresh_ready(run)
    assert run.tasks["T-01"]["state"] == "ready"


@pytest.mark.asyncio
async def test_two_problems_keep_one_blocker_after_first_release(bench) -> None:
    run = await _run(bench)
    run.tasks["T-02"]["state"] = "done"
    await _block(bench, run, "P-1", "T-01")
    await _block(bench, run, "P-2", "T-01")
    bench._refresh_ready(run)
    assert set(run.tasks["T-01"]["rework_blocked_by"]) == {"P-1", "P-2"}
    bench.rework_blockers[run.id]["T-01"].pop("P-1")
    bench._refresh_ready(run)
    assert run.tasks["T-01"]["state"] == "blocked"
    assert run.tasks["T-01"]["rework_blocked_by"] == ["P-2"]


@pytest.mark.asyncio
async def test_manual_pause_blocks_even_without_problem_blocker(bench) -> None:
    run = await _run(bench)
    bench.rework_blockers[run.id] = {"": {"human:owner": "人工暂停"}}
    bench._refresh_ready(run)
    assert run.tasks["T-01"]["state"] == "blocked"
    assert "human:owner" in run.tasks["T-01"]["rework_blocked_by"]


@pytest.mark.asyncio
async def test_projection_pending_blocks_new_dispatch(bench) -> None:
    run = await _run(bench)
    run.artifacts["rework"] = {"projection_pending": True}
    bench._refresh_ready(run)
    assert all(task["state"] == "blocked" for task in run.tasks.values())
    assert await bench.schedule_once(run) == []

@pytest.mark.asyncio
async def test_stale_to_ready_respects_blocker_and_dependencies(bench, monkeypatch) -> None:
    run = await _run(bench)

    async def fake_execute(run, code):
        return {"state": run.tasks[code]["state"], "kind": "fake"}

    monkeypatch.setattr(bench, "execute_task", fake_execute)
    run.tasks["T-01"]["state"] = "stale"
    run.tasks["T-02"]["state"] = "done"
    await bench._schedule_once_locked(run, allowed=None)
    assert run.tasks["T-01"]["state"] == "ready"
    bench.rework_blockers[run.id] = {"T-01": {"P-1": "rework"}}
    run.tasks["T-01"]["state"] = "stale"
    await bench._schedule_once_locked(run, allowed=None)
    assert run.tasks["T-01"]["state"] == "stale"


@pytest.mark.asyncio
async def test_conflict_task_is_not_dispatched_while_rework_blocked(bench) -> None:
    run = await _run(bench)
    run.tasks["T-01"]["state"] = "ready"
    run.tasks["T-01"]["conflict_resolve"] = True
    bench.rework_blockers[run.id] = {"T-01": {"P-1": "rework"}}
    started = await bench._schedule_once_locked(run, allowed=None)
    assert "T-01" not in started


@pytest.mark.asyncio
async def test_release_does_not_remove_human_pause_key(bench) -> None:
    from app.workflow.rework.service import ReworkService

    run = await _run(bench)
    bench.rework_blockers[run.id] = {"": {"human:P-1": "人工暂停"}, "T-01": {"P-1": "rework"}}
    await ReworkService(bench)._release_blockers(run, "P-1")
    assert bench.rework_blockers[run.id][""] == {"human:P-1": "人工暂停"}
    assert "T-01" not in bench.rework_blockers[run.id]
