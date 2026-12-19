"""05A identity, 05B bindings, 05C checks, and assembled execution contracts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.discussion import planning_v2_1 as planner
from app.schemas.planning_v2_1 import BindingsOutputV21
from tests.integration import test_planning_v2_1_protocol as protocol

from app.discussion.planning_v2 import assemble_plan
from app.discussion.planning_v2_1 import (
    assign_task_identities,
    binding_errors,
    business_assertion_errors,
    check_errors,
    compose_package,
    files_available_at_completion,
    should_rerun_package,
)
from app.schemas.docs import DesignDoc, SpecDoc, WorkPackage
from app.schemas.planning_v2 import PackageTasksOutput, PackagesOutput, StrategyOutput
from tests.integration.test_planning_v2 import DESIGN, SPEC


def _registry() -> dict:
    artifact = {
        "artifact_id": "ART-001",
        "kind": "interface",
        "ref": "C1",
        "provider_package": "W1",
        "consumer_packages": ["W2", "W3"],
        "purpose": "双方通过同一接口读取保存结果",
        "acceptance_indexes": ["AC-001"],
        "evidence": ["C1"],
    }
    return {"artifacts": [artifact], "by_id": {"ART-001": artifact}, "by_key": {}, "retired_ids": []}


def _intent(title: str, *, kind: str = "impl", role: str = "coder", sources: list[str] | None = None) -> dict:
    return {
        "title": title,
        "description": title,
        "module": "M1",
        "kind": kind,
        "role": role,
        "priority": "P0",
        "sources": sources or ["F1"],
        "done": "结果可被验收",
    }


def _writers():
    return BindingsOutputV21(status="ready", bindings=[
        dict(task_code="L1", write_set=["src/a.py"], outputs=["src/a.py"]),
        dict(task_code="L2", depends_on=["L1"], write_set=["src/a.py"], outputs=["src/a.py"]),
    ])


def _validate(output, *, interface=False, foreign=False):
    registry = _registry()
    if not interface:
        registry["artifacts"][0].update(kind="file", ref="src/a.py")
    ownership = [SimpleNamespace(package_code="W2", write_ownership=["src"])] if foreign else []
    return planner._validate_bindings(
        output, package_code="W1", assigned=[dict(local_code=c) for c in ("L1", "L2")],
        registry=registry, packages_output=SimpleNamespace(assignments=ownership), limits={},
    )


def test_infer_unique_file_provider():
    output = _writers()
    for _ in range(2):
        assert not _validate(output)
        assert [row.provides for row in output.bindings] == [[], ["ART-001"]]


@pytest.mark.parametrize("case", ["unordered", "cycle", "consumer", "wrong", "interface", "empty", "foreign"])
def test_inference_never_grants_rights(case):
    output = _writers()
    first, last = output.bindings
    if case == "unordered":
        last.depends_on.clear()
    elif case == "cycle":
        first.depends_on.append("L2")
    elif case == "consumer":
        first.consumes.append("ART-001")
    elif case == "wrong":
        first.provides.append("ART-001")
    elif case == "empty":
        first.write_set.clear()
    before = output.model_dump()
    assert _validate(output, interface=case == "interface", foreign=case == "foreign")
    assert output.model_dump() == before


@pytest.mark.parametrize("publish_first", [True, False])
def test_normalized_output_cannot_prove_provides(publish_first):
    output = _writers()
    output.bindings[-1].outputs.clear()
    if not publish_first:
        output.bindings[0].outputs.clear()
    for _ in range(2):
        assert _validate(output)
        assert not output.bindings[-1].outputs


@pytest.mark.asyncio
async def test_compiled_binding_survives_resume(tmp_path, monkeypatch):
    adapt = protocol.v21_controlled_payloads
    invoke = planner._invoke_substage
    seen = []

    def omit(*args, **kwargs):
        data = adapt(*args, **kwargs)
        data["bindings:W1"]["bindings"][0]["provides"].remove("ART-001")
        return data

    async def resume(**kwargs):
        result = await invoke(**kwargs)
        if kwargs["substage"] == "05B" and kwargs["package"] == "W1":
            saved = kwargs["state"]["packages"]["W1"]["substages"]["05B"]
            assert "ART-001" in saved["output"]["bindings"][0]["provides"]
            assert (await invoke(**kwargs)) is saved
            seen.append(saved["output"]["bindings"])
        return result

    def compose(**kwargs):
        if kwargs["package_code"] == "W1":
            assert kwargs["bindings"] == seen[0]
            seen.append("composed")
        return compose_package(**kwargs)

    monkeypatch.setattr(protocol, "v21_controlled_payloads", omit)
    monkeypatch.setattr(planner, "_invoke_substage", resume)
    monkeypatch.setattr(planner, "compose_package", compose)
    await protocol.test_explicit_v21_reaches_pending_plan_without_tasks(tmp_path)
    assert "composed" in seen


def test_task_identity_on_insert() -> None:
    previous = [
        {"local_code": "L1", "global_code": "W1-01", "title": "保存", "module": "M1", "kind": "impl", "role": "coder"},
        {"local_code": "L2", "global_code": "W1-02", "title": "读取", "module": "M1", "kind": "impl", "role": "coder"},
    ]
    intents = [_intent("接通"), _intent("保存"), _intent("读取")]
    assigned, mapping = assign_task_identities("W1", intents, previous)
    assert [item["local_code"] for item in assigned] == ["L3", "L1", "L2"]
    assert mapping["L1"] == "W1-01"
    assert mapping["L3"] == "W1-03"


def test_chain_bindings_and_available_files() -> None:
    registry = _registry()
    intents = [
        {**_intent("提供接口"), "local_code": "L1", "global_code": "W1-01"},
    ]
    bindings = [
        {
            "task_code": "L1",
            "depends_on": [],
            "write_set": ["src/record.py"],
            "outputs": ["src/record.py"],
            "local_inputs": [],
            "provides": ["ART-001"],
            "consumes": [],
        }
    ]
    errors = binding_errors(package_code="W1", assigned=intents, bindings=bindings, registry=registry)
    assert errors == []
    cycle = binding_errors(
        package_code="W1",
        assigned=[
            {**_intent("甲"), "local_code": "L1", "global_code": "W1-01"},
            {**_intent("乙"), "local_code": "L2", "global_code": "W1-02"},
        ],
        bindings=[
            {"task_code": "L1", "depends_on": ["L2"], "write_set": ["src/a.py"], "outputs": ["src/a.py"], "local_inputs": [], "provides": [], "consumes": []},
            {"task_code": "L2", "depends_on": ["L1"], "write_set": ["src/b.py"], "outputs": ["src/b.py"], "local_inputs": [], "provides": [], "consumes": []},
        ],
        registry=registry,
    )
    assert any("环" in item for item in cycle)
    unordered = binding_errors(
        package_code="W1",
        assigned=[
            {**_intent("甲"), "local_code": "L1", "global_code": "W1-01"},
            {**_intent("乙"), "local_code": "L2", "global_code": "W1-02"},
        ],
        bindings=[
            {"task_code": "L1", "depends_on": [], "write_set": ["src/record.py"], "outputs": ["src/record.py"], "local_inputs": [], "provides": [], "consumes": []},
            {"task_code": "L2", "depends_on": [], "write_set": ["src/record.py"], "outputs": [], "local_inputs": [], "provides": [], "consumes": []},
        ],
        registry=registry,
    )
    assert any("无序写同一文件" in item for item in unordered)
    serial = binding_errors(
        package_code="W1",
        assigned=[
            {**_intent("甲"), "local_code": "L1", "global_code": "W1-01"},
            {**_intent("乙"), "local_code": "L2", "global_code": "W1-02"},
        ],
        bindings=[
            {"task_code": "L1", "depends_on": [], "write_set": ["src/record.py"], "outputs": [], "local_inputs": [], "provides": [], "consumes": []},
            {"task_code": "L2", "depends_on": ["L1"], "write_set": ["src/record.py"], "outputs": ["src/record.py"], "local_inputs": [], "provides": ["ART-001"], "consumes": []},
        ],
        registry=registry,
    )
    assert serial == []
    fictional = binding_errors(
        package_code="W2",
        assigned=[{**_intent("读取", kind="test", role="tester"), "local_code": "L1", "global_code": "W2-01"}],
        bindings=[
            {"task_code": "L1", "depends_on": [], "write_set": ["tests/test_record.py"], "outputs": ["tests/test_record.py"], "local_inputs": ["L1", "W1.outputs"], "provides": [], "consumes": ["ART-001"]}
        ],
        registry=registry,
    )
    assert any("虚构输入" in item for item in fictional)
    available = files_available_at_completion(
        "L1",
        [{"task_code": "L1", "depends_on": [], "outputs": ["tests/test_record.py"], "local_inputs": ["src/future.py"], "consumes": []}],
        set(),
    )
    assert "tests/test_record.py" in available
    assert "src/future.py" not in available


def test_check_available_at_completion_rejects_future_and_disguised_inputs() -> None:
    assigned = [{**_intent("验证", kind="test", role="tester"), "local_code": "L1", "global_code": "W2-01"}]
    bindings = [
        {
            "task_code": "L1",
            "depends_on": [],
            "write_set": ["tests/test_record.py"],
            "outputs": ["tests/test_record.py"],
            "local_inputs": ["src/future.py"],
            "provides": [],
            "consumes": [],
        }
    ]
    future = check_errors(
        package_code="W2",
        assigned=assigned,
        bindings=bindings,
        checks=[
            {
                "task_code": "L1",
                "acceptance": [{"cmd": ["pytest", "tests/test_future.py"], "pass_criteria": "断言重新打开仍看到已保存内容", "from_criterion": "AC-002"}],
                "manual_steps": [],
            }
        ],
        registry=_registry(),
        acceptance_index=[{"index": "AC-002", "text": "重新打开仍看到已保存内容", "manual": False}],
    )
    assert any("尚不可用" in item or "冒充" in item for item in future), future
    inline = check_errors(
        package_code="W2",
        assigned=assigned,
        bindings=bindings,
        checks=[
            {
                "task_code": "L1",
                "acceptance": [{"cmd": ["python", "-c", "print(1)"], "pass_criteria": "断言重新打开仍看到已保存内容", "from_criterion": "AC-002"}],
                "manual_steps": [],
            }
        ],
        registry=_registry(),
        acceptance_index=[{"index": "AC-002", "text": "重新打开仍看到已保存内容", "manual": False}],
        baseline_files={"src/future.py"},
    )
    assert any("python -c" in item or "验收命令" in item for item in inline)
    weak = business_assertion_errors(
        {"cmd": ["pytest", "tests/test_record.py"], "pass_criteria": "断言页面出现保存成功提示", "from_criterion": "AC-001"},
        known_indexes={"AC-001"},
        criterion_text="保存后显示成功提示",
    )
    assert weak == []


def test_assembled_execution_contract_uses_persisted_codes() -> None:
    registry = _registry()
    index = [
        {"index": "AC-001", "text": "保存后显示成功提示", "manual": False, "requirement_code": "F1"},
        {"index": "AC-002", "text": "重新打开仍看到已保存内容", "manual": True, "requirement_code": "F1"},
    ]
    composed = {}
    annotations = {}
    for code, role, kind, title in (
        ("W1", "coder", "impl", "提供记录接口"),
        ("W2", "tester", "test", "验证保存结果"),
        ("W3", "coder", "integration", "接通页面"),
    ):
        provides = ["ART-001"] if code == "W1" else []
        consumes = ["ART-001"] if code in {"W2", "W3"} else []
        path = {"W1": "src/record.py", "W2": "tests/test_record.py", "W3": "src/app.py"}[code]
        output, errors, meta = compose_package(
            package_code=code,
            intents=[{**_intent(title, kind=kind, role=role, sources=["F1"]), "local_code": "L1", "global_code": f"{code}-01", "module": "M1" if code != "W3" else "M2"}],
            bindings=[
                {
                    "task_code": "L1",
                    "depends_on": [],
                    "write_set": [path],
                    "outputs": [path],
                    "local_inputs": [],
                    "provides": provides,
                    "consumes": consumes,
                }
            ],
            checks=[
                {
                    "task_code": "L1",
                    "acceptance": [{"cmd": ["node", "--check", path] if code != "W2" else ["pytest", path], "pass_criteria": "断言保存后显示成功提示", "from_criterion": "AC-001"}],
                    "manual_steps": ["人工打开页面确认"] if code == "W1" else [],
                }
            ],
            registry=registry,
            identity_map={"L1": f"{code}-01"},
            acceptance_index=index,
            known_sources={"F1", "M1", "M2", "C1", "S1"},
            modules={"M1", "M2"},
            baseline_files=set(),
            package_module="M1" if code != "W3" else "M2",
        )
        assert errors == [], errors
        composed[code] = output
        annotations[code] = meta["annotations"]
    assert annotations["W1"]["W1-01"]["manual_steps"] == ["人工打开页面确认"]
    from app.schemas.planning_v2 import PackageAssignment

    assignment = PackageAssignment(
        package_code="W1",
        scope="实现保存",
        acceptance_indexes=["AC-001", "AC-002"],
        deliverables=["src/record.py"],
        write_ownership=["src/record.py"],
        completion_criteria=["可检查"],
        complexity="低",
        complexity_reason="单一职责",
        implementation_owner="W1",
        verification_owner="W2",
        integration_owner="W3",
    ).model_dump()
    packages = PackagesOutput.model_validate(
        {
            "status": "ready",
            "work_packages": [
                WorkPackage(code="W1", title="实现", module="M1", sources=["F1"]).model_dump(),
                WorkPackage(code="W2", title="验证", module="M1", sources=["F1"]).model_dump(),
                WorkPackage(code="W3", title="接通", module="M2", sources=["F1"]).model_dump(),
            ],
            "assignments": [assignment],
        }
    )
    graph, summary, errors = assemble_plan(
        packages_output=packages,
        package_outputs={code: PackageTasksOutput.model_validate(item.model_dump()) for code, item in composed.items()},
        spec=SpecDoc.model_validate(SPEC),
        design=DesignDoc.model_validate(DESIGN),
        acceptance_index=index,
        extra_sources=[],
        capacity_points=8,
        max_points_per_task=2,
        identity_map={code: {"L1": f"{code}-01"} for code in composed},
        deferrable_artifacts={"C1"},
    )
    assert errors == [], errors
    tasks = {task.code: task for task in graph.tasks}
    assert set(tasks) == {"W1-01", "W2-01", "W3-01"}
    assert all(not str(task).startswith("L") for task in graph.tasks)
    assert "ART-" not in str(graph.model_dump())
    handoffs = summary["handoffs"]
    providers = [item for item in handoffs if item["artifact"] == "C1" and item["direction"] == "provide"]
    consumers = [item for item in handoffs if item["artifact"] == "C1" and item["direction"] == "consume"]
    assert {item["global_task_code"] for item in providers} == {"W1-01"}
    assert {item["global_task_code"] for item in consumers} == {"W2-01", "W3-01"}
    assert tasks["W2-01"].depends_on == []
    assert tasks["W3-01"].depends_on == []
    stored = {"status": "completed", "input_digest": "abc", "substages": {"05C": {"status": "completed"}}}
    assert should_rerun_package(stored, "abc") is False
    assert should_rerun_package(stored, "def") is True
