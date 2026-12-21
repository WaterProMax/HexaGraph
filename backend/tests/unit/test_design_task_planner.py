from __future__ import annotations

import copy

from app.schemas.docs import DesignDoc, SpecDoc
from app.services.design_task_planner import compile_plan

SPEC = SpecDoc.model_validate({
    "features": [{
        "code": "F1", "kind": "功能", "title": "保存待办", "acceptance": ["保存后刷新仍存在"],
        "sources": ["§1"], "priority": "P2",
    }],
    "nonfunc": [{
        "code": "NF1", "kind": "非功能", "title": "本机持久化", "acceptance": ["重启后数据仍在"],
        "sources": ["§2"], "priority": "P1",
    }],
})
DESIGN = DesignDoc.model_validate({
    "modules": [
        {"code": "M1", "name": "数据", "responsibility": "保存", "sources": ["F1"], "provides": ["C1"]},
        {"code": "M2", "name": "页面", "responsibility": "展示", "sources": ["F1"], "depends_on": ["M1"]},
    ],
    "interfaces": [{"code": "C1", "provider": "M1", "consumers": ["M2"]}],
})
CATALOG = [["node", "--test"], ["python", "-m", "pytest", "-q"], ["npm", "test"]]


def task(code: str, module: str = "M1", path: str = "src/a.js", **extra) -> dict:
    value = {
        "code": code, "title": code, "kind": "impl", "module": module,
        "sources": ["F1"], "description": "实现", "write_set": [path], "outputs": [path],
        "acceptance": [{"cmd": ["node", "--test"], "pass_criteria": "通过", "from_criterion": "F1"}],
        "depends_on": [], "points": 2, "priority": "P0", "role": "coder",
    }
    value.update(extra)
    return value


def test_compile_plan_assigns_stable_ids_batches_and_reports_coverage() -> None:
    raw = {"tasks": [
        task("TMP-B", module="M2", path="src/ui.js", depends_on=["TMP-A"]),
        task("TMP-A", module="M1", path="src/a.js"),
    ]}
    result = compile_plan(
        raw, SPEC, DESIGN, capacity_points=40, command_catalog=CATALOG,
        whitelist=["node", "python", "npm"],
    )
    assert result.ok, result.errors
    assert [item.code for item in result.graph.tasks] == ["T-01", "T-02"]
    by_title = {item.title: item for item in result.graph.tasks}
    assert by_title["TMP-B"].depends_on == ["T-01"]
    assert result.batches == [["T-01"], ["T-02"]]
    assert result.coverage["F1"] == ["T-01", "T-02"]


def test_compile_plan_rejects_missing_module_interface_and_uncovered_acceptance() -> None:
    raw = {"tasks": [
        task("T-01", module="M9", sources=["F9"], accepts="bad"),
    ]}
    raw["tasks"][0]["acceptance"][0]["from_criterion"] = "C9"
    result = compile_plan(
        raw, SPEC, DESIGN, capacity_points=40, command_catalog=CATALOG,
        whitelist=["node", "python", "npm"],
    )
    assert not result.ok
    text = " | ".join(result.errors)
    assert "未知模块 M9" in text
    assert "未知来源 F9" in text
    assert "C9" in text
    assert result.graph is None
    assert result.task_errors and set(result.task_errors) <= {"T-01"}


def test_compile_plan_resolves_human_readable_acceptance_criterion_prefix() -> None:
    raw = {"tasks": [
        task("T-01", acceptance=[{
            "cmd": ["node", "--test"], "pass_criteria": "保存后刷新仍存在",
            "from_criterion": "F1 保存后刷新仍存在",
        }]),
        task("T-02", path="src/b.js", acceptance=[{
            "cmd": ["node", "--test"], "pass_criteria": "契约通过",
            "from_criterion": "F1–F4 接口契约",
        }]),
    ]}
    result = compile_plan(
        raw, SPEC, DESIGN, capacity_points=40, command_catalog=CATALOG,
        whitelist=["node", "python", "npm"],
    )
    assert result.ok, result.errors
    assert result.graph.tasks[0].acceptance[0].from_criterion == "F1"
    assert result.graph.tasks[1].acceptance[0].from_criterion == "F1"


def test_compile_plan_rejects_cycle_self_dependency_and_bad_command() -> None:
    raw = {"tasks": [
        task("T-01", depends_on=["T-01"], acceptance=[
            {"cmd": ["sh", "-c", "echo ok"], "pass_criteria": "ok", "from_criterion": "F1"}
        ]),
        task("T-02", path="src/b.js", depends_on=["T-03"]),
        task("T-03", path="src/c.js", depends_on=["T-02"]),
    ]}
    result = compile_plan(
        raw, SPEC, DESIGN, capacity_points=40, command_catalog=CATALOG,
        whitelist=["node", "python", "npm"],
    )
    assert not result.ok
    assert any("自依赖" in error for error in result.errors)
    assert any("循环依赖" in error for error in result.errors)
    assert any("未在批准命令目录" in error or "不允许" in error for error in result.errors)
    assert result.localized_tasks == ["T-01", "T-02", "T-03"]


def test_compile_plan_rejects_scope_conflicts_and_capacity() -> None:
    raw = {"tasks": [
        task("T-01", path="src/app/*.js"),
        task("T-02", path="src/app/a.js"),
    ]}
    result = compile_plan(
        raw, SPEC, DESIGN, capacity_points=3, command_catalog=CATALOG,
        whitelist=["node", "python", "npm"],
    )
    assert not result.ok
    assert any("写集重叠" in error for error in result.errors)
    assert any("容量" in error or "超出" in error for error in result.errors)


def test_compile_plan_does_not_mutate_input_and_is_deterministic() -> None:
    raw = {"tasks": [task("TMP-1")]}
    original = copy.deepcopy(raw)
    first = compile_plan(raw, SPEC, DESIGN, capacity_points=40, command_catalog=CATALOG, whitelist=["node", "python"])
    second = compile_plan(raw, SPEC, DESIGN, capacity_points=40, command_catalog=CATALOG, whitelist=["node", "python"])
    assert raw == original
    assert first.graph.model_dump() == second.graph.model_dump()
    assert first.batches == second.batches
