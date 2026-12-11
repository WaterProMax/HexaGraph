from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from app.events.bus import BUS
from app.schemas.rework import TaskBlocker
from app.storage.models import EventRow, ProjectRow, ReworkOutboxRow, RunRow
from app.workflow.rework.events import EventOutbox, deliver_pending, pending_events
from app.workflow.rework.repository import BlockerRepository
from tests.p1_support import install_plan, make_bench


@pytest.fixture
async def bench(tmp_path: Path):
    bench = make_bench(tmp_path / "data")
    await bench._ensure_db()
    try:
        yield bench
    finally:
        await bench.close()


async def _run(bench, code: str = "T-01"):
    project = bench.create_project("rework-events")
    run = bench.create_run(project["id"], "idea")
    install_plan(bench, run, [code])
    async with bench.db_session() as session:
        session.add(ProjectRow(id=project["id"], name=project["name"]))
        session.add(
            RunRow(
                id=run.id,
                project_id=project["id"],
                idea="idea",
                limits_json="{}",
            )
        )
        await session.commit()
    return run


@pytest.mark.asyncio
async def test_outbox_is_not_visible_before_commit(bench) -> None:
    run = await _run(bench)
    async with bench.db_session() as session:
        await EventOutbox(session).enqueue(
            run.id, "k1", "rework.problem_reported", subject="P-1", payload={"x": 1}
        )
        await session.flush()
        assert await pending_events(session, run.id) == 1
        assert (await session.execute(select(EventRow))).scalars().all() == []
        await session.rollback()
    async with bench.db_session() as session:
        assert await pending_events(session, run.id) == 0
        assert (await session.execute(select(EventRow))).scalars().all() == []


@pytest.mark.asyncio
async def test_commit_then_deliver_once_and_replay_is_idempotent(bench) -> None:
    run = await _run(bench)
    async with bench.db_session() as session:
        await EventOutbox(session).enqueue(run.id, "k1", "rework.problem_reported", subject="P-1")
        await EventOutbox(session).enqueue(run.id, "k1", "rework.problem_reported", subject="P-1")
        await session.commit()
    async with bench.db_session() as session:
        assert len((await session.execute(select(ReworkOutboxRow))).scalars().all()) == 1
        delivered = await deliver_pending(session, BUS, run_id=run.id)
        await session.commit()
        BUS.notify_many(delivered)
    assert len(delivered) == 1
    async with bench.db_session() as session:
        events = (await session.execute(select(EventRow).order_by(EventRow.seq))).scalars().all()
        replay = await deliver_pending(session, BUS, run_id=run.id)
        await session.commit()
    assert len(events) == 1
    assert replay == []
    assert events[0].payload_json.find("event_key") >= 0


@pytest.mark.asyncio
async def test_outbox_and_normal_emit_share_one_sequence(bench) -> None:
    run = await _run(bench)
    async with bench.db_session() as session:
        await BUS.emit(session, run.id, "task.state_changed", "T-01", {"code": "T-01"})
        await EventOutbox(session).enqueue(run.id, "k1", "rework.problem_reported", subject="P-1")
        await session.commit()
    async with bench.db_session() as session:
        await deliver_pending(session, BUS, run_id=run.id)
        await session.commit()
    async with bench.db_session() as session:
        events = (await session.execute(select(EventRow).order_by(EventRow.seq))).scalars().all()
    seqs = [event.seq for event in events]
    assert len(seqs) == 2
    assert len(seqs) == len(set(seqs))
    assert seqs == list(range(seqs[0], seqs[0] + 2))


@pytest.mark.asyncio
async def test_restart_restores_blockers_and_does_not_unblock_tasks(tmp_path: Path) -> None:
    data = tmp_path / "restart"
    bench = make_bench(data)
    await bench._ensure_db()
    run = await _run(bench)
    run.tasks["T-01"]["state"] = "ready"
    bench._persist_snapshot(run)
    async with bench.db_session() as session:
        await BlockerRepository(session).add(
            TaskBlocker(
                run_id=run.id,
                problem_id="P-1",
                task_code="T-01",
                owner_kind="problem",
                owner_id="P-1",
                reason="rework",
            )
        )
        await BlockerRepository(session).add(
            TaskBlocker(
                run_id=run.id,
                problem_id="P-human",
                task_code="",
                owner_kind="human",
                owner_id="owner",
                reason="人工暂停",
            )
        )
        await session.commit()
    run_id = run.id
    await bench.close()

    restarted = make_bench(data)
    await restarted._ensure_db()
    try:
        assert "T-01" in restarted.rework_blockers[run_id]
        assert "human:P-human" in restarted.rework_blockers[run_id][""]
        restarted._refresh_ready(restarted.runs[run_id])
        assert restarted.runs[run_id].tasks["T-01"]["state"] == "blocked"
        assert await restarted.schedule_once(restarted.runs[run_id]) == []
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_projection_pending_blocks_dispatch(bench) -> None:
    run = await _run(bench)
    run.tasks["T-01"]["state"] = "ready"
    run.artifacts["rework"] = {"projection_pending": True}
    bench._refresh_ready(run)
    assert run.tasks["T-01"]["state"] == "blocked"
    assert run.tasks["T-01"]["rework_blocked_by"]

@pytest.mark.asyncio
async def test_outbox_delivery_does_not_notify_sse_before_commit(bench) -> None:
    run = await _run(bench)
    queue = BUS.subscribe(run.id)
    try:
        async with bench.db_session() as session:
            await EventOutbox(session).enqueue(run.id, "k-commit", "rework.problem_reported", subject="P-1")
            delivered = await deliver_pending(session, BUS, run_id=run.id)
            # The outbox row is delivered inside the transaction, but subscribers
            # must stay dark until the caller commits.
            assert queue.empty()
            await session.commit()
            BUS.notify_many(delivered)
        assert not queue.empty()
    finally:
        BUS.unsubscribe(run.id, queue)
