from __future__ import annotations

import pytest

from app.discussion.planning import PackageTaskBatch, _prepare_package_tasks
from app.schemas.docs import DesignDoc, SpecDoc, TaskCard, WorkPackage


def _task(code: str, deps: list[str]) -> TaskCard:
    return TaskCard(
        code=code, title=code, module="M1", sources=["F1"], kind="impl",
        description="Implement one behavior", write_set=[f"src/{code}.py"],
        outputs=[f"src/{code}.py"], depends_on=deps, points=1, priority="P0",
        role="coder",
        acceptance=[{
            "cmd": ["python", "-m", "pytest", "-q"],
            "pass_criteria": "tests pass", "from_criterion": "F1",
        }],
    )


def _prepare(tasks: list[TaskCard]):
    batch = PackageTaskBatch(tasks=tasks)
    package = WorkPackage(code="W2", title="Feature", module="M1", sources=["F1"])
    spec = SpecDoc(features=[{
        "code": "F1", "kind": "功能", "title": "Feature",
        "acceptance": ["Works"], "sources": ["S1"], "priority": "P0",
    }])
    design = DesignDoc(modules=[{
        "code": "M1", "name": "Feature", "responsibility": "Implement feature", "sources": ["F1"],
    }])
    return _prepare_package_tasks(package, batch, len(tasks), spec, design, set())


def test_self_dependency_is_removed_without_losing_real_prerequisites(caplog):
    caplog.set_level("WARNING")
    tasks = [
        _task("L1", []), _task("L2", ["L1"]),
        _task("L3", ["L1", "L3", "L1", "L2"]),
    ]
    before = [task.model_dump() for task in tasks]
    errors, prepared = _prepare(tasks)

    assert errors == []
    assert [task.code for task in prepared] == ["W2-01", "W2-02", "W2-03"]
    assert prepared[2].depends_on == ["W2-01", "W2-02"]
    assert prepared[1].depends_on == ["W2-01"]
    assert all(task.parent == "W2" for task in prepared)
    assert [task.model_dump() for task in tasks] == before
    assert "removed self-dependency from L3" in caplog.text
    again_errors, again = _prepare(tasks)
    assert again_errors == []
    assert [task.model_dump() for task in again] == [task.model_dump() for task in prepared]


def test_task_with_only_self_dependencies_becomes_a_root():
    errors, tasks = _prepare([_task("L3", ["L3", "L3"])])
    assert errors == []
    assert tasks[0].depends_on == []


@pytest.mark.parametrize("deps", [
    [["L2"], ["L1"]],
    [["L2"], ["L3"], ["L1"]],
    [["L1", "L2"], ["L1"]],
])
def test_real_dependency_cycles_are_not_silently_removed(deps):
    errors, tasks = _prepare([_task(f"L{i + 1}", items) for i, items in enumerate(deps)])
    assert errors
    assert "L1" in errors[0] and "L2" in errors[0]
    assert tasks[0].code == "L1"
    assert "L2" in tasks[0].depends_on


def test_missing_dependency_is_not_silently_removed():
    errors, tasks = _prepare([_task("L1", ["L1", "L404"])])
    assert errors and any("L404" in error for error in errors)
    assert tasks[0].depends_on == ["L404"]


def test_duplicate_task_codes_are_still_rejected():
    errors, _ = _prepare([_task("L1", []), _task("L1", [])])
    assert errors


@pytest.mark.parametrize("cmd", [
    ["node", "-e", "const m=require('./src/record.js');if(!m.STORAGE_KEY)process.exit(1)"],
    ["node", "-e", "if(!Array.isArray([])||!true)process.exit(1)"],
    ["npm", "test", "&&", "npm", "run", "build"],
    ["python", "-c", "print(1)"],
])
def test_invalid_acceptance_is_rejected_before_package_is_accepted(cmd):
    task = _task("L1", [])
    task.acceptance[0].cmd = cmd

    errors, prepared = _prepare([task])

    assert any("L1 验收命令不可执行" in error for error in errors)
    assert prepared[0].code == "L1"
    assert task.acceptance[0].cmd == cmd


@pytest.mark.parametrize("cmd, extra_files", [
    (["node", "--test", "tests/record.test.js"], ["tests/record.test.js"]),
    (["node", "--check", "src/record.js"], ["src/record.js"]),
    (["npm", "test"], []),
    (["python", "-m", "pytest", "-q"], []),
])
def test_file_based_acceptance_is_allowed(cmd, extra_files):
    task = _task("L1", [])
    task.acceptance[0].cmd = cmd
    if extra_files:
        task.write_set = [*task.write_set, *extra_files]
        task.outputs = [*task.outputs, *extra_files]

    errors, prepared = _prepare([task])

    assert errors == []
    assert prepared[0].acceptance[0].cmd == cmd


def test_file_based_acceptance_is_rejected_when_the_test_file_is_not_produced():
    task = _task("L1", [])
    task.acceptance[0].cmd = ["node", "--test", "tests/record.test.js"]

    errors, prepared = _prepare([task])

    assert any("tests/record.test.js" in error for error in errors)
    assert prepared[0].code == "L1"


def test_grep_acceptance_command_is_rejected_with_actionable_hint():
    task = _task("L1", [])
    task.acceptance[0].cmd = ["grep", "-n", "def greet", "src/L1.py"]

    errors, _prepared = _prepare([task])

    assert any("grep" in error and "pytest" in error for error in errors)


def test_duplicate_impl_against_prior_package_is_rejected():
    prior = _task("W1-01", [])
    prior.parent = "W1"
    prior.write_set = ["src/greet.py", "tests/test_greet.py"]
    prior.outputs = ["src/greet.py", "tests/test_greet.py"]

    dup = _task("L1", [])
    dup.write_set = ["src/greet.py", "tests/test_greet.py"]
    dup.outputs = ["src/greet.py", "tests/test_greet.py"]
    dup.acceptance[0].cmd = ["python", "-m", "pytest", "-q", "tests/test_greet.py"]

    batch = PackageTaskBatch(tasks=[dup])
    package = WorkPackage(code="W3", title="Duplicate", module="M1", sources=["F1"])
    spec = SpecDoc(features=[{
        "code": "F1", "kind": "功能", "title": "Feature",
        "acceptance": ["Works"], "sources": ["S1"], "priority": "P0",
    }])
    design = DesignDoc(modules=[{
        "code": "M1", "name": "Feature", "responsibility": "Implement feature", "sources": ["F1"],
    }])

    errors, _prepared = _prepare_package_tasks(package, batch, 1, spec, design, {"W1"}, prior_tasks=[prior])
    assert any("W1-01" in error and "重复写入" in error for error in errors)


def test_prepare_folds_later_test_file_into_impl_acceptance():
    impl = _task("L1", [])
    impl.write_set = ["src/greet.py"]
    impl.outputs = ["src/greet.py"]
    impl.acceptance[0].cmd = ["python", "-m", "pytest", "-q", "tests/test_greet.py"]
    tester = _task("L2", ["L1"])
    tester.kind = "test"
    tester.role = "tester"
    tester.write_set = ["tests/test_greet.py"]
    tester.outputs = ["tests/test_greet.py"]
    tester.acceptance[0].cmd = ["python", "-m", "pytest", "-q", "tests/test_greet.py"]

    errors, prepared = _prepare([impl, tester])
    assert errors == []
    assert "tests/test_greet.py" in prepared[0].write_set
    assert "tests/test_greet.py" in prepared[0].outputs
    assert "tests/test_greet.py" not in prepared[1].write_set
    assert prepared[1].depends_on == ["W2-01"]


def test_later_package_test_task_can_verify_files_produced_by_prior_package():
    prior = _task("W1-01", [])
    prior.parent = "W1"
    prior.write_set = ["src/greet.py", "tests/test_greet.py"]
    prior.outputs = ["src/greet.py", "tests/test_greet.py"]

    tester = _task("L1", [])
    tester.kind = "test"
    tester.role = "tester"
    tester.write_set = ["tests/test_greet_cli.py"]
    tester.outputs = ["tests/test_greet_cli.py"]
    tester.acceptance[0].cmd = ["python", "-m", "pytest", "-q", "tests/test_greet.py", "tests/test_greet_cli.py"]

    batch = PackageTaskBatch(tasks=[tester])
    package = WorkPackage(code="W2", title="CLI Tests", module="M1", sources=["F1"])
    spec = SpecDoc(features=[{
        "code": "F1", "kind": "功能", "title": "Feature",
        "acceptance": ["Works"], "sources": ["S1"], "priority": "P0",
    }])
    design = DesignDoc(modules=[{
        "code": "M1", "name": "Feature", "responsibility": "Implement feature", "sources": ["F1"],
    }])

    errors, prepared = _prepare_package_tasks(package, batch, 1, spec, design, {"W1"}, prior_tasks=[prior])
    assert errors == []
    assert prepared[0].code == "W2-01"


def test_small_project_work_packages_and_target_task_count():
    from types import SimpleNamespace
    from app.discussion.planning import _target_tasks_for_package
    from app.docs.checks import check_work_packages
    from app.schemas.docs import TaskGraph

    spec = SpecDoc(features=[
        {"code": f"F-0{i}", "kind": "功能", "title": f"Feat {i}", "acceptance": ["ok"], "sources": ["S1"], "priority": "P0"}
        for i in range(1, 5)
    ])
    design = DesignDoc(modules=[
        {"code": "M1", "name": "Greet", "responsibility": "Greet CLI", "sources": ["F-01", "F-02", "F-03", "F-04"]},
    ])
    one_pkg = [WorkPackage(code="W1", title="Greet", module="M1", sources=["F-01", "F-02", "F-03", "F-04"])]
    two_pkgs = [
        WorkPackage(code="W1", title="Impl", module="M1", sources=["F-01", "F-02"]),
        WorkPackage(code="W2", title="Tests", module="M1", sources=["F-03", "F-04"]),
    ]
    assert check_work_packages(TaskGraph(tasks=[], work_packages=one_pkg), spec, design) == []
    assert check_work_packages(TaskGraph(tasks=[], work_packages=two_pkgs), spec, design) == []

    bench = SimpleNamespace(limits={"plan": {"min_tasks_per_package": 1, "max_tasks_per_package": 5}})
    assert _target_tasks_for_package(bench, spec, package_count=1) == 1
    assert _target_tasks_for_package(bench, spec, package_count=2) == 1
    assert _target_tasks_for_package(bench, spec, package_count=3) == 1


def test_link_acceptance_file_dependencies_wires_cross_package_file_producers():
    from app.discussion.planning import _link_acceptance_file_dependencies

    impl = _task("W1-01", [])
    impl.parent = "W1"
    impl.write_set = ["src/greet.py", "tests/test_greet.py"]
    impl.outputs = ["src/greet.py", "tests/test_greet.py"]

    tester = _task("W2-01", [])
    tester.parent = "W2"
    tester.kind = "test"
    tester.write_set = ["tests/test_cli.py"]
    tester.outputs = ["tests/test_cli.py"]
    tester.acceptance[0].cmd = ["python", "-m", "pytest", "-q", "tests/test_greet.py", "tests/test_cli.py"]

    _link_acceptance_file_dependencies([impl, tester], ["W1", "W2"])
    assert tester.depends_on == ["W1-01"]


def test_prune_redundant_empty_tasks_drops_duplicate_empty_verification_task_and_package():
    from app.discussion.planning import _prune_redundant_empty_tasks

    impl = _task("W1-01", [])
    impl.parent = "W1"
    impl.sources = ["F-01", "F-02"]
    impl.write_set = ["src/greet.py", "tests/test_greet.py"]
    impl.outputs = ["src/greet.py", "tests/test_greet.py"]
    impl.acceptance[0].cmd = ["python", "-m", "pytest", "-q", "tests/test_greet.py"]

    dup_verify = _task("W2-01", ["W1-01"])
    dup_verify.parent = "W2"
    dup_verify.kind = "test"
    dup_verify.role = "tester"
    dup_verify.sources = ["F-03", "F-04"]
    dup_verify.write_set = []
    dup_verify.outputs = []
    dup_verify.acceptance[0].cmd = ["python", "-m", "pytest", "-q", "tests/test_greet.py"]

    pkgs = [
        WorkPackage(code="W1", title="Impl", module="M1", sources=["F-01", "F-02"]),
        WorkPackage(code="W2", title="Verify", module="M1", sources=["F-03", "F-04"]),
    ]
    tasks, active_pkgs = _prune_redundant_empty_tasks([impl, dup_verify], pkgs)
    assert [t.code for t in tasks] == ["W1-01"]
    assert set(tasks[0].sources) == {"F-01", "F-02", "F-03", "F-04"}
    assert [p.code for p in active_pkgs] == ["W1"]


def test_prune_redundant_empty_tasks_keeps_distinct_readonly_verification_task():
    from app.discussion.planning import _prune_redundant_empty_tasks

    impl = _task("W1-01", [])
    impl.parent = "W1"
    impl.write_set = ["src/greet.py", "tests/test_greet.py"]
    impl.outputs = ["src/greet.py", "tests/test_greet.py"]
    impl.acceptance[0].cmd = ["python", "-m", "pytest", "-q", "tests/test_greet.py"]

    suite_verify = _task("W2-01", ["W1-01"])
    suite_verify.parent = "W2"
    suite_verify.kind = "test"
    suite_verify.role = "tester"
    suite_verify.write_set = []
    suite_verify.outputs = []
    suite_verify.acceptance[0].cmd = ["python", "-m", "pytest", "-q"]

    pkgs = [
        WorkPackage(code="W1", title="Impl", module="M1", sources=["F1"]),
        WorkPackage(code="W2", title="Full Suite", module="M1", sources=["F1"]),
    ]
    tasks, active_pkgs = _prune_redundant_empty_tasks([impl, suite_verify], pkgs)
    assert [t.code for t in tasks] == ["W1-01", "W2-01"]
    assert [p.code for p in active_pkgs] == ["W1", "W2"]
