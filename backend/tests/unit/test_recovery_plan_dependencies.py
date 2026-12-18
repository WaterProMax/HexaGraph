from __future__ import annotations

from graphlib import TopologicalSorter

from app.schemas.docs import DesignDoc, TaskCard, TaskGraph, WorkPackage
from app.workflow.rework.plan_repair import repair_plan_dependencies


def recovery_graph():
    def task(code, parent, module, kind, deps, output):
        return TaskCard(
            code=code, title=code, parent=parent, module=module, kind=kind, role="tester" if kind == "test" else "coder",
            sources=["F1"], description="d", write_set=[output], outputs=[output], depends_on=deps, points=1, priority="P0",
            acceptance=[{"cmd": ["node", "--test", "tests/a.test.js"], "pass_criteria": "passes", "from_criterion": "F1"}],
        )
    return TaskGraph(tasks=[
        task("CORE", "W1", "M1", "impl", [], "src/storage.js"),
        task("BUSINESS", "W3", "M3", "impl", ["CORE", "REPORT"], "src/business.js"),
        task("FIXTURE", "W8", "M1", "scaffold", [], "tests/fixtures.js"),
        task("INTEGRATE", "W8", "M3", "integration", ["FIXTURE"], "tests/flow.test.js"),
        task("OFFLINE", "W8", "M1", "test", ["FIXTURE"], "tests/offline.test.js"),
        task("REPORT", "W8", "M1", "doc", ["INTEGRATE", "OFFLINE"], "docs/acceptance.md"),
    ], work_packages=[
        WorkPackage(code="W1", title="Core", module="M1", sources=["F1"]),
        WorkPackage(code="W3", title="Business", module="M3", sources=["F1"]),
        WorkPackage(code="W8", title="Integration", module="M1", sources=["F1"]),
    ])


def recovery_design():
    return DesignDoc(modules=[
        {"code": "M1", "name": "Core", "responsibility": "storage", "sources": ["F1"]},
        {"code": "M3", "name": "Business", "responsibility": "application", "sources": ["F1"], "depends_on": ["M1"]},
    ])


def test_integration_waits_for_application_without_reverse_cycle_and_without_mutating_baseline():
    graph = recovery_graph()
    before = graph.model_dump()
    repaired, changes = repair_plan_dependencies(graph, recovery_design())
    by_code = {task.code: task for task in repaired.tasks}
    assert by_code["BUSINESS"].depends_on == ["CORE"]
    assert {"BUSINESS", "CORE", "FIXTURE"} <= set(by_code["INTEGRATE"].depends_on)
    assert "BUSINESS" in by_code["OFFLINE"].depends_on
    assert not by_code["FIXTURE"].depends_on
    assert graph.model_dump() == before
    TopologicalSorter({task.code: task.depends_on for task in repaired.tasks}).prepare()
    assert {change["task_code"] for change in changes} == {"BUSINESS", "INTEGRATE", "OFFLINE"}
    _, again = repair_plan_dependencies(repaired, recovery_design())
    assert again == []
