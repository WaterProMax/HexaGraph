"""Deterministic dependency corrections, always applied as a PLAN candidate.

A verification package is a consumer of implemented modules, even when its
outline is anchored to the storage module. It must not become that module's
provider and therefore a prerequisite of the application it verifies.
"""

from __future__ import annotations

from graphlib import TopologicalSorter
from typing import Any

from app.schemas.docs import DesignDoc, TaskGraph


def _provides_business(task: Any) -> bool:
    if task.kind not in {"impl", "scaffold", "stub"}:
        return False
    paths = task.outputs or task.write_set
    return any(
        not str(path).replace("\\", "/").lower().startswith(("tests/", "test/", "docs/", "audit/"))
        for path in paths
    )


def repair_plan_dependencies(graph: TaskGraph, design: DesignDoc) -> tuple[TaskGraph, list[dict[str, Any]]]:
    result = graph.model_copy(deep=True)
    tasks = {task.code: task for task in result.tasks}
    original = {code: set(task.depends_on) for code, task in tasks.items()}
    packages = {task.parent for task in tasks.values() if task.parent}
    verification_packages = {
        code for code in packages
        if any(task.parent == code and task.kind in {"integration", "test"} for task in tasks.values())
        and not any(task.parent == code and _provides_business(task) for task in tasks.values())
    }
    providers: dict[str, set[str]] = {}
    for task in tasks.values():
        # A scoped follow-up patches an existing provider. Only its explicit
        # consumers need this new barrier, not every completed module client.
        if (task.depends_on and task.code == task.depends_on[0] + "-R1"
                and all(dep in tasks and any(path.startswith(("test/", "tests/")) and path in task.write_set
                                             for path in tasks[dep].write_set) for dep in task.depends_on[1:])
                and task.inputs and set(task.inputs) <= set(task.outputs)
                and task.depends_on[0] in tasks and set(task.inputs) <= set(tasks[task.depends_on[0]].outputs)
                and any(task.code in other.depends_on for other in tasks.values())):
            continue
        if _provides_business(task):
            providers.setdefault(task.module, set()).add(task.code)

    # Remove the generated reverse barrier, retaining an explicitly consumed
    # verification artifact if a task really names it as an input.
    for task in tasks.values():
        if task.parent in verification_packages:
            continue
        task.depends_on = [
            code for code in task.depends_on
            if code not in tasks or tasks[code].parent not in verification_packages
            or set(task.inputs) & set(tasks[code].outputs)
        ]

    module_deps = {module.code: set(module.depends_on) for module in design.modules}
    for task in tasks.values():
        aggregate = task.parent in verification_packages and task.kind in {"integration", "test"}
        if aggregate:
            required = set(providers)
        elif not any(tasks.get(code) and tasks[code].parent == task.parent for code in task.depends_on):
            required = set(module_deps.get(task.module, set()))
        else:
            required = set()
        for module in required:
            candidates = {
                code for code in providers.get(module, set())
                if tasks[code].parent != task.parent and code != task.code
            }
            # A chain's last provider proves the earlier providers through its
            # own dependencies; independent providers must all be present.
            used = {dep for code in candidates for dep in tasks[code].depends_on if dep in candidates}
            task.depends_on = sorted(set(task.depends_on) | (candidates - used))

    TopologicalSorter({code: task.depends_on for code, task in tasks.items()}).prepare()
    changes = []
    for code, task in tasks.items():
        before = original[code]
        after = set(task.depends_on)
        if before != after:
            changes.append({
                "task_code": code, "title": task.title,
                "before": sorted(before), "after": sorted(after),
                "added": sorted(after - before), "removed": sorted(before - after),
                "reason": "联调/测试消费真实业务产物；验证工作包不能成为被测业务的反向前置",
            })
    return result, changes
