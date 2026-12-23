"""Phase 6A A5: one dispatch selector reserves scopes, filters auth/state and
applies to normal and conflict-resolution batches."""
from __future__ import annotations

import asyncio

import pytest

from app.orchestrator.scheduler import select_tasks
from app.schemas.docs import TaskGraph
from app.services.runtime import Workbench
from tests.p1_support import install_plan, make_bench, make_card


async def _bench(tmp_path):
    bench = make_bench(tmp_path / "data")
    await bench._ensure_db()
    project = bench.create_project("phase6a-dispatch")
    run = bench.create_run(project["id"], "dispatch selection")
    return bench, run


def _graph(cards):
    return TaskGraph(tasks=cards)


def test_batch_reserves_overlapping_scopes_and_backfills_independent_task():
    a = make_card("T-01", write_set=["src/a.py"])
    b = make_card("T-02", write_set=["src/a.py"])
    c = make_card("T-03", write_set=["docs/x.md"])
    graph = _graph([a, b, c])
    states = {"T-01": "ready", "T-02": "ready", "T-03": "ready"}
    picked = select_tasks(graph, states, concurrency=3)
    codes = {card.code for card in picked}
    assert len(picked) == 2
    assert codes in ({"T-01", "T-03"}, {"T-02", "T-03"})
    assert "T-03" in codes

    # Running scopes use the same strict glob/directory/normalized overlap rules.
    for running_scope, candidate_scope in [
        (["src/*.py"], ["src/a.py"]),
        (["src"], ["src/a.py"]),
        (["src/**/*.py"], ["src/nested/a.py"]),
        (["src\\a.py"], ["src/a.py"]),
        (["src/"], ["src/a.py"]),
    ]:
        running = [make_card("T-90", write_set=running_scope)]
        candidate = make_card("T-91", write_set=candidate_scope)
        graph = _graph([candidate])
        assert select_tasks(
            graph, {"T-91": "ready"}, running=running, concurrency=2,
        ) == []
    # Disjoint globs must not be serialized.
    running = [make_card("T-90", write_set=["src/*.py"])]
    candidate = make_card("T-91", write_set=["src/nested/a.py"])
    graph = _graph([candidate])
    assert [c.code for c in select_tasks(graph, {"T-91": "ready"}, running=running, concurrency=2)] == ["T-91"]


async def test_unauthorized_high_priority_does_not_consume_slot(tmp_path):
    high = make_card("T-01", write_set=["src/a.py"])
    second = make_card("T-02", write_set=["src/b.py"])
    third = make_card("T-03", write_set=["src/c.py"])
    graph = _graph([high, second, third])
    states = {code: "ready" for code in ("T-01", "T-02", "T-03")}
    # allowed=None means all tasks; allowed=set() means none (different states).
    assert [c.code for c in select_tasks(graph, states, concurrency=2, allowed=None)] == ["T-01", "T-02"]
    assert select_tasks(graph, states, concurrency=2, allowed=set()) == []
    picked = select_tasks(graph, states, concurrency=2, allowed={"T-02", "T-03"})
    assert [c.code for c in picked] == ["T-02", "T-03"]
    # Already-started tasks are filtered before filling slots and do not consume one.
    picked = select_tasks(graph, states, concurrency=2, started={"T-02"})
    assert [c.code for c in picked] == ["T-01", "T-03"]
    # Invalid/unknown scope blocks that task only, never grants whole-repo writes.
    broken = make_card("T-04", write_set=["../outside.py"])
    fine = make_card("T-05", write_set=["docs/x.md"])
    graph2 = _graph([broken, fine])
    assert [c.code for c in select_tasks(
        graph2, {"T-04": "ready", "T-05": "ready"}, concurrency=2,
    )] == ["T-05"]


async def test_conflict_ready_obeys_slots_scope_and_budget(tmp_path):
    bench, run = await _bench(tmp_path)
    try:
        normal = make_card("T-01", write_set=["src/a.py"])
        independent = make_card("T-02", write_set=["docs/x.md"])
        run.artifacts["plan"] = TaskGraph(tasks=[normal, independent]).model_dump()
        bench._materialize_tasks(run)
        conflict = make_card("T-03", write_set=["src/a.py"])
        run.tasks["T-03"] = {
            "id": f"{run.id}:T-03", "code": "T-03", "state": "ready", "revision": 1,
            "card": conflict.model_dump(), "repair_rounds": 0, "signatures": [],
            "evidence": [], "paused": False, "locked_by": "", "tokens_used": 0,
            "prev_output": "", "review_issues": [], "conflict_resolve": True,
            "conflict_of": "T-01",
        }
        run.limits["orchestrator"]["concurrency"] = 2

        active: set[str] = set()
        max_active = 0
        overlap_seen = False

        async def fake_execute(_run, code):
            nonlocal max_active, overlap_seen
            if {"T-01", "T-03"}.issubset(active | {code}):
                overlap_seen = True
            active.add(code)
            max_active = max(max_active, len(active))
            await asyncio.sleep(0.01)
            active.discard(code)
            return {"state": "done", "kind": code}

        bench.execute_task = fake_execute
        started = await bench._schedule_once_locked(run, allowed=None)
        assert len(started) == 3
        assert max_active <= 2 and not overlap_seen
        # First batch includes the independent task and only one src/a.py writer.
        assert "T-02" in started[:2]
        assert not {"T-01", "T-03"}.issubset(set(started[:2]))

        # Reset started tasks to ready and verify budget and authorization filters
        # apply to the conflict task through the same selector.
        for task in run.tasks.values():
            task["state"] = "ready"
            task.pop("rework_blocked_by", None)
            task.pop("blocked_by", None)
        run.tasks["T-01"]["tokens_used"] = 10_000_000
        run.tasks["T-02"]["tokens_used"] = 10_000_000
        started = await bench._schedule_once_locked(run, allowed={"T-01", "T-02"})
        assert "T-03" not in started and started == []
        run.tasks["T-01"]["tokens_used"] = 0
        run.tasks["T-02"]["tokens_used"] = 0
        started = await bench._schedule_once_locked(run, allowed={"T-03"})
        assert started == ["T-03"]
    finally:
        await bench.close()


async def test_consumer_waits_for_published_dependency(tmp_path):
    bench, run = await _bench(tmp_path)
    try:
        cards = [
            make_card("T-01", write_set=["src/a.py"]),
            make_card("T-02", write_set=["docs/x.md"]).model_copy(update={"depends_on": ["T-01"]}),
        ]
        graph = _graph(cards)
        assert select_tasks(graph, {"T-01": "ready", "T-02": "ready"}) == [cards[0]]
        assert select_tasks(graph, {"T-01": "running", "T-02": "ready"}) == []
        assert [c.code for c in select_tasks(
            graph, {"T-01": "done", "T-02": "ready"},
        )] == ["T-02"]
        # Skipped dependency only unlocks when it is in skip_continue.
        assert select_tasks(graph, {"T-01": "skipped", "T-02": "ready"}) == []
        assert [c.code for c in select_tasks(
            graph, {"T-01": "skipped", "T-02": "ready"}, skip_continue={"T-01"},
        )] == ["T-02"]

        run.artifacts["plan"] = graph.model_dump()
        bench._materialize_tasks(run)
        assert run.tasks["T-02"]["state"] in {"pending", "blocked"}
        run.tasks["T-01"]["state"] = "done"
        bench._refresh_ready(run)
        assert run.tasks["T-02"]["state"] == "ready"
    finally:
        await bench.close()


async def test_real_scheduler_entry_respects_concurrency_and_scope_order(tmp_path):
    bench, run = await _bench(tmp_path)
    try:
        cards = [
            make_card("T-01", write_set=["src/a.py"]),
            make_card("T-02", write_set=["src/a.py"]),
            make_card("T-03", write_set=["docs/x.md"]),
            make_card("T-04", write_set=["src/b.py"]),
        ]
        run.artifacts["plan"] = TaskGraph(tasks=cards).model_dump()
        bench._materialize_tasks(run)
        run.limits["orchestrator"]["concurrency"] = 2
        active: set[str] = set()
        max_active = 0
        starts: list[str] = []
        overlap_seen = False

        async def fake_execute(_run, code):
            nonlocal max_active, overlap_seen
            if {"T-01", "T-02"}.issubset(active | {code}):
                overlap_seen = True
            starts.append(code)
            active.add(code)
            max_active = max(max_active, len(active))
            await asyncio.sleep(0.02)
            active.discard(code)
            return {"state": "done", "kind": code}

        bench.execute_task = fake_execute
        started = await bench.schedule_once(run)
        # The scheduler drains all ready work in batches; each batch is bounded
        # by real concurrency and never contains both overlapping writers.
        assert set(started) == {"T-01", "T-02", "T-03", "T-04"}
        assert max_active <= 2 and not overlap_seen
        assert not {"T-01", "T-02"}.issubset(set(starts[:2]))
        assert set(starts[:2]) & {"T-03", "T-04"}
    finally:
        await bench.close()
