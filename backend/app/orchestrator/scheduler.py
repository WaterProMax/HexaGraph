from __future__ import annotations

from typing import Iterable

from app.docs.checks import critical_path
from app.execution.scope_paths import normalize_scope_path, scopes_overlap
from app.schemas.docs import TaskCard, TaskGraph

PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2}


def _normalized_scope(task: TaskCard) -> list[str] | None:
    """Normalize a task write scope; None means the scope is unknown/invalid.

    Unknown scopes are blocked for that task by the selector. They never grant
    repository-wide permission and never silently become an empty scope.
    """
    patterns = list(task.write_set or [])
    try:
        return [normalize_scope_path(pattern) for pattern in patterns]
    except ValueError:
        return None


def conflicts_with_running(task: TaskCard, running: Iterable[TaskCard]) -> bool:
    task_scope = _normalized_scope(task)
    if task_scope is None:
        return True
    for other in running:
        other_scope = _normalized_scope(other)
        if other_scope is None:
            # Cannot prove non-overlap against a running task whose scope is
            # invalid: stay conservative and block the new candidate.
            return True
        if scopes_overlap(task_scope, other_scope):
            return True
    return False


def critical_remaining(graph: TaskGraph, states: dict[str, str]) -> dict[str, int]:
    tasks = {t.code: t for t in graph.tasks}
    memo: dict[str, int] = {}

    def walk(code: str) -> int:
        if code in memo:
            return memo[code]
        if states.get(code) in {"done", "skipped", "cancelled"}:
            memo[code] = 0
            return 0
        task = tasks[code]
        downs = [o.code for o in graph.tasks if code in o.depends_on]
        memo[code] = task.points + max((walk(d) for d in downs), default=0)
        return memo[code]

    for code in tasks:
        walk(code)
    return memo


def select_tasks(
    graph: TaskGraph,
    states: dict[str, str],
    *,
    run_paused: bool = False,
    paused: set[str] | None = None,
    locked: set[str] | None = None,
    running: list[TaskCard] | None = None,
    concurrency: int = 6,
    budget_exhausted: set[str] | None = None,
    skip_continue: set[str] | None = None,
    allowed: set[str] | None = None,
    started: set[str] | None = None,
) -> list[TaskCard]:
    if run_paused:
        return []
    paused = paused or set()
    locked = locked or set()
    running = running or []
    budget_exhausted = budget_exhausted or set()
    skip_continue = skip_continue or set()
    started = started or set()
    remaining = critical_remaining(graph, states)
    slots = max(0, concurrency - len(running))
    if slots == 0:
        return []
    # Occupied write scopes: every actual running task plus scopes reserved by
    # tasks already selected in this batch. Invalid running scopes block every
    # candidate conservatively until reconciled.
    occupied: list[str] = []
    for other in running:
        other_scope = _normalized_scope(other)
        if other_scope is None:
            occupied = ["**"]
            break
        occupied.extend(other_scope)
    ready: list[TaskCard] = []
    for task in graph.tasks:
        state = states.get(task.code, "pending")
        if state != "ready":
            continue
        if task.code in paused or task.code in locked or task.code in started:
            continue
        if allowed is not None and task.code not in allowed:
            continue
        if not _deps_done(task, states, skip_continue):
            continue
        if task.code in budget_exhausted:
            continue
        if _normalized_scope(task) is None:
            # Unknown scope is blocked for this task, not interpreted as a
            # repository-wide write permission.
            continue
        ready.append(task)
    ready.sort(
        key=lambda t: (
            -remaining.get(t.code, 0),
            PRIORITY_RANK[t.priority],
            t.points,
            t.code,
        )
    )
    picked: list[TaskCard] = []
    for task in ready:
        if len(picked) >= slots:
            break
        task_scope = _normalized_scope(task)
        if task_scope is None:
            continue
        if scopes_overlap(task_scope, occupied):
            continue
        picked.append(task)
        occupied.extend(task_scope)
    return picked


def _deps_done(task: TaskCard, states: dict[str, str], skip_continue: set[str]) -> bool:
    for dep in task.depends_on:
        st = states.get(dep, "pending")
        if st == "done":
            continue
        if st == "skipped" and dep in skip_continue:
            continue
        return False
    return True


def _overlap(left: list[str], right: list[str]) -> bool:
    for a in left:
        for b in right:
            if a == b or a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/"):
                return True
    return False


def path_highlight(graph: TaskGraph) -> list[str]:
    return critical_path(graph)
