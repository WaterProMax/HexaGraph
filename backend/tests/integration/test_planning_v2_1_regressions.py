"""Regression coverage for Leader planning v2.1.1 repair boundaries."""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.discussion import planning as discussion_planning
from app.discussion import planning_v2_1 as planner
from app.discussion.planning_v2_1_repair import _acceptance_omits, apply_patches
from app.discussion import planning_v2 as v2
from app.discussion.planning_v2_1 import (
    _merge_package_retry,
    _normalize_serial_writes,
    _preflight_candidate,
    _route_upstream,
    _validate_bindings,
    _write_scope_errors,
    binding_errors,
    capture_freeze,
    commit_substage,
    load_prompt_bundle_v21,
    snapshot_from_controlled,
    v21_controlled_payloads,
)
from app.discussion.planning_v2_1_repair import apply_patch, execute_repair_plan
from app.execution.baseline import hash_artifact
from app.schemas.docs import DesignDoc, SpecDoc
from app.schemas.planning_v2 import PackageTasksOutput, PackagesOutput, StrategyOutput
from app.schemas.planning_v2_1 import PackagesOutputV21, TaskBinding
from tests.integration.test_planning_v2 import (
    _app,
    _product_review,
    _seed_planning_v2,
    _technical_review,
)


def _cases():
    path = Path(__file__).resolve().parents[3] / "scripts" / "planning_v2_eval_cases.py"
    spec = importlib.util.spec_from_file_location("planning_v2_eval_cases_reg", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _row(code: str, module: str, sources: list[str], accepted: list[str]) -> dict:
    return {
        "code": code,
        "title": f"包 {code}",
        "module": module,
        "sources": sources,
        "acceptance_indexes": accepted,
    }


def _assignment(code: str, accepted: list[str]) -> dict:
    return {
        "package_code": code,
        "scope": f"范围 {code}",
        "acceptance_indexes": accepted,
        "deliverables": [f"src/{code}.py"],
        "write_ownership": [f"src/{code}.py"],
        "completion_criteria": ["结果可验收"],
        "complexity": "低",
        "complexity_reason": "单一职责",
        "implementation_owner": code,
        "verification_owner": code,
        "integration_owner": code,
    }


def _packages(*, assignments: list[dict] | None = None, rows: list[dict] | None = None):
    return PackagesOutputV21.model_validate(
        {
            "status": "ready",
            "work_packages": rows
            or [
                _row("W1", "M1", ["F1"], ["AC-001"]),
                _row("W2", "M1", ["F1"], ["AC-002"]),
            ],
            "assignments": assignments
            or [_assignment("W1", ["AC-001"]), _assignment("W2", ["AC-002"])],
        }
    )


def _acceptance_index() -> list[dict]:
    return [
        {"index": "AC-001", "text": "保存后页面显示成功提示", "manual": False, "requirement_code": "F1"},
        {"index": "AC-002", "text": "重新打开仍看到刚才保存的内容", "manual": False, "requirement_code": "F1"},
    ]


def test_a01_04a_freeze_by_code_reorder_reject_unknown_and_true_blocked() -> None:
    first = _packages(
        rows=[
            _row("W1", "M1", ["F1"], ["AC-001"]),
            _row("W2", "BAD", ["BADSRC"], ["AC-001"]),
        ],
        assignments=[_assignment("W1", ["AC-001"]), _assignment("W2", ["AC-001"])],
    )
    # First retry fixes ownership but keeps only the module error and reorders rows.
    retry_one = _packages(
        rows=[
            _row("W2", "BAD", ["F1"], ["AC-002"]),
            _row("W1", "M1", ["F1"], ["AC-001"]),
        ],
        assignments=[_assignment("W2", ["AC-002"]), _assignment("W1", ["AC-001"])],
    )
    issues = _merge_package_retry(first, retry_one, {"M1"}, {"F1"}, {"AC-001", "AC-002"})
    assert issues == []
    assert [row.code for row in retry_one.work_packages] == ["W1", "W2"]
    assert retry_one.work_packages[0].sources == ["F1"]
    assert retry_one.work_packages[1].module == "BAD"
    assert retry_one.assignments[0].acceptance_indexes == ["AC-001"]
    assert retry_one.assignments[1].acceptance_indexes == ["AC-002"]

    # Model again breaks ownership (swapped) and adds an unknown index.
    retry_two = _packages(
        rows=[
            _row("W1", "M1", ["F1"], ["AC-002"]),
            _row("W2", "M2", ["F1"], ["AC-001", "AC-999"]),
        ],
        assignments=[_assignment("W1", ["AC-002"]), _assignment("W2", ["AC-001", "AC-999"])],
    )
    assert _merge_package_retry(retry_one, retry_two, {"M1", "M2"}, {"F1"}, {"AC-001", "AC-002"}) == []
    assert retry_two.work_packages[1].module == "M2"
    # Frozen unique owners win; unknown AC is left for validation to reject.
    assert retry_two.assignments[0].acceptance_indexes == ["AC-001"]
    assert retry_two.assignments[1].acceptance_indexes == ["AC-002", "AC-999"]
    # Validate with real parsed project documents from the record fixture.
    cases = _cases()
    spec_doc, design_doc, _body = cases._record_spec_design()
    errors = v2.validate_packages(
        PackagesOutput.model_validate(retry_two.model_dump(exclude_none=True)),
        acceptance_index=_acceptance_index(),
        spec=SpecDoc.model_validate(spec_doc),
        design=DesignDoc.model_validate(design_doc),
        extra_sources=set(),
        min_packages=1,
        max_packages=10,
    )
    assert any("AC-999" in item for item in errors), errors

    # Renumbering/removing a package is rejected, not guessed.
    changed = _packages(rows=[_row("W1", "M1", ["F1"], ["AC-001", "AC-002"])], assignments=[_assignment("W1", ["AC-001", "AC-002"])])
    changed_issues = _merge_package_retry(retry_one, changed, {"M1"}, {"F1"}, {"AC-001", "AC-002"})
    assert changed_issues == ["04A 局部重试不得增删或重编号工作包，请沿用原有包和责任记录"]

    # A genuine business blocker still passes 04A validation and is not frozen as a retry defect.
    blocked = PackagesOutputV21.model_validate(
        {
            "status": "blocked",
            "blockers": [
                {
                    "code": "B-1",
                    "evidence": ["批准验收要求失败后退款，另一条批准验收要求失败后不退款"],
                    "impact": "两条业务规则互斥，无法同时实现",
                    "needed": "业务负责人裁决",
                    "owner": "提出人",
                }
            ],
        }
    )
    assert v2.validate_packages(
        PackagesOutput.model_validate(blocked.model_dump(exclude_none=True)),
        acceptance_index=_acceptance_index(),
        spec=SpecDoc.model_validate(spec_doc),
        design=DesignDoc.model_validate(design_doc),
        extra_sources=set(),
        min_packages=1,
        max_packages=10,
    ) == []


def _binding(code: str, *, deps=None, writes=None, outputs=None, inputs=None) -> TaskBinding:
    return TaskBinding.model_validate(
        {
            "task_code": code,
            "depends_on": deps or [],
            "write_set": writes or [],
            "outputs": outputs or [],
            "local_inputs": inputs or [],
            "provides": [],
            "consumes": [],
        }
    )


def _registry() -> dict:
    artifact = {
        "artifact_id": "ART-001",
        "kind": "interface",
        "ref": "C1",
        "provider_package": "W1",
        "consumer_packages": ["W2", "W3"],
        "purpose": "接口交付",
        "acceptance_indexes": ["AC-001"],
        "evidence": ["C1"],
    }
    return {"artifacts": [artifact], "by_id": {"ART-001": artifact}, "by_key": {}, "retired_ids": []}


def _assigned(*codes: str) -> list[dict]:
    return [
        {
            "local_code": code,
            "global_code": f"W1-0{index}",
            "title": code,
            "description": code,
            "module": "M1",
            "kind": "impl",
            "role": "coder",
            "priority": "P0",
            "sources": ["F1"],
            "acceptance_indexes": [],
            "done": "可验收",
        }
        for index, code in enumerate(codes, start=1)
    ]


def test_a03_two_and_three_serial_writers_external_reader_and_errors() -> None:
    path = "src/record.py"
    two = [
        _binding("L1", writes=[path], outputs=[path]),
        _binding("L2", deps=["L1"], writes=[path], outputs=[path]),
    ]
    _normalize_serial_writes(two)
    assert two[0].outputs == []
    assert two[1].outputs == [path]
    assert binding_errors(package_code="W1", assigned=_assigned("L1", "L2"), bindings=[row.model_dump() for row in two], registry={"artifacts": []}) == []

    three = [
        _binding("L1", writes=[path], outputs=[path]),
        _binding("L2", deps=["L1"], writes=[path], outputs=[path], inputs=[path]),
        _binding("L3", deps=["L2"], writes=[path], outputs=[path], inputs=[path]),
    ]
    _normalize_serial_writes(three)
    assert [row.outputs for row in three] == [[], [], [path]]
    assert [row.local_inputs for row in three] == [[], [], []]
    assert binding_errors(package_code="W1", assigned=_assigned("L1", "L2", "L3"), bindings=[row.model_dump() for row in three], registry={"artifacts": []}) == []

    # Same-package legal input: a reader consumes the ancestor's stable file output.
    reader = _binding("L4", deps=["L3"], writes=["tests/read.py"], outputs=["tests/read.py"], inputs=[path])
    combo = [*three, reader]
    assert binding_errors(package_code="W1", assigned=_assigned("L1", "L2", "L3", "L4"), bindings=[row.model_dump() for row in combo], registry={"artifacts": []}) == []

    # External reader in another package consumes through the registry, not by claiming file ownership.
    external = _binding("L1", writes=["tests/test_record.py"], outputs=["tests/test_record.py"])
    external.provides = []
    external.consumes = ["ART-001"]
    assert binding_errors(package_code="W2", assigned=_assigned("L1"), bindings=[external.model_dump()], registry=_registry()) == []

    # Unordered writers keep explicit path and both publishers.
    unordered = [
        _binding("L1", writes=[path], outputs=[path]),
        _binding("L2", writes=[path], outputs=[]),
    ]
    unordered_errors = binding_errors(package_code="W1", assigned=_assigned("L1", "L2"), bindings=[row.model_dump() for row in unordered], registry={"artifacts": []})
    assert any(item == f"无序写同一文件: {path} (L1、L2)" or f"无序写同一文件: {path} (L2、L1)" == item for item in unordered_errors), unordered_errors

    # Cycle aborts normalization and reports cycle plus path.
    cyclic = [
        _binding("L1", deps=["L2"], writes=[path], outputs=[path]),
        _binding("L2", deps=["L1"], writes=[path], outputs=[path]),
    ]
    _normalize_serial_writes(cyclic)
    assert [row.outputs for row in cyclic] == [[path], [path]]
    cycle_errors = binding_errors(package_code="W1", assigned=_assigned("L1", "L2"), bindings=[row.model_dump() for row in cyclic], registry={"artifacts": []})
    assert any("成环" in item for item in cycle_errors), cycle_errors

    # Mis-publisher and provable final publisher are both named before normalization can fix them.
    raw = [
        _binding("L1", writes=[path], outputs=[path]),
        _binding("L2", deps=["L1"], writes=[path], outputs=[]),
    ]
    raw_errors = binding_errors(package_code="W1", assigned=_assigned("L1", "L2"), bindings=[row.model_dump() for row in raw], registry={"artifacts": []})
    assert f"W1/L1.outputs 应移除 {path}；唯一最终发布者为 L2，中间修改用 depends_on 排序" in raw_errors
    assert "最终交付者 L2 必须发布 src/record.py" in raw_errors


def _limits(extra: dict | None = None) -> dict:
    return {"max_write_files": 1, **(extra or {})}


def test_write_scope_rejects_in_generation_and_patch_preflight() -> None:
    packages = _packages()
    assigned = _assigned("L1", "L2")
    # Generation: 05B validation includes write-scope checks.
    over = SimpleNamespace(
        status="ready",
        blockers=[],
        upstream_issue=None,
        bindings=[
            _binding("L1", writes=["tests/test_record.py", "tests/other.py"], outputs=["tests/test_record.py"]),
            _binding("L2", writes=["tests/reader.py"], outputs=["tests/reader.py"]),
        ],
    )
    errors = _validate_bindings(
        over,
        package_code="W2",
        assigned=[{**row, "local_code": code} for row, code in zip(assigned, ("L1", "L2"))],
        registry=_registry(),
        packages_output=packages,
        limits=_limits(),
    )
    assert "W2/L1 写集文件超过 1" in errors
    assert any("tests/other.py" in item for item in errors) or any("写集文件超过" in item for item in errors)

    bad_path = SimpleNamespace(
        status="ready",
        blockers=[],
        upstream_issue=None,
        bindings=[
            _binding("L1", writes=["tests\\test_record.py"], outputs=["tests/test_record.py"]),
            _binding("L2", writes=["tests/reader.py"], outputs=["tests/reader.py"]),
        ],
    )
    path_errors = _write_scope_errors("W2", [item.model_dump() for item in bad_path.bindings], packages, _limits())
    assert "W2/L1 请使用规范工作区相对路径: tests\\test_record.py" in path_errors

    other_owner = SimpleNamespace(
        status="ready",
        blockers=[],
        upstream_issue=None,
        bindings=[
            _binding("L1", writes=["src/record.py"], outputs=["tests/test_record.py"]),
            _binding("L2", writes=["tests/reader.py"], outputs=["tests/reader.py"]),
        ],
    )
    owned_packages = _packages(
        assignments=[
            {**_assignment("W1", ["AC-001"]), "write_ownership": ["src/record.py"]},
            {**_assignment("W2", ["AC-002"]), "write_ownership": ["tests/test_record.py"]},
        ]
    )
    other_errors = _write_scope_errors("W2", [item.model_dump() for item in other_owner.bindings], owned_packages, _limits())
    assert any("W2/L1 写入了其他工作包 W1 负责的路径 src/record.py" in item for item in other_errors), other_errors

    # PATCH preflight applies the same write-scope checks after a legal field replacement.
    cases = _cases()
    spec_doc, design_doc, _body = cases._record_spec_design()
    spec = SpecDoc.model_validate(spec_doc)
    design = DesignDoc.model_validate(design_doc)
    fixture = cases.controlled_record_fixture(
        goal="保存并重新打开",
        observation_1="保存后显示成功提示",
        observation_2="重新打开仍看到已保存内容",
        expected_1="显示成功提示",
        expected_2="重新打开读回内容",
    )
    snapshot = snapshot_from_controlled(
        {"packages": fixture["packages"], "strategy": fixture["strategy"], "tasks": fixture["tasks"]},
        design=design,
        acceptance_index=_acceptance_index(),
        salt="scope",
    )
    binding_grant = next(row for row in snapshot["catalog"] if row["package"] == "W2" and row["substage"] == "05B")
    for replacements, limits in (
        ({"write_set": ["tests/test_record.py", "tests/extra.py"]}, _limits()),
        ({"write_set": ["tests\\test_record.py"], "outputs": ["tests\\test_record.py"]}, _limits()),
        ({"write_set": ["src/record.py", "tests/test_record.py"]}, {**_limits(), "max_write_files": 2}),
    ):
        candidate = copy.deepcopy(snapshot)
        patched = apply_patch(
            candidate,
            binding_grant,
            {
                "base_version": 1,
                "target_id": binding_grant["target_id"],
                "base_digest": binding_grant["base_digest"],
                "replacements": replacements,
            },
        )
        assert patched["ok"] is True, patched["errors"]
        before = copy.deepcopy(patched["snapshot"]["packages"])
        preflight_errors = _preflight_candidate(
            patched["snapshot"],
            {"W2"},
            PackagesOutput.model_validate(fixture["packages"]),
            spec,
            design,
            StrategyOutput.model_validate(fixture["strategy"]),
            _acceptance_index(),
            set(),
            limits,
            {"authorized": False, "files": []},
        )
        assert preflight_errors, replacements
        assert patched["snapshot"]["packages"] == before
        if "tests\\test_record.py" in replacements.get("write_set", []):
            assert any(
                "非法路径" in item or "规范工作区相对路径" in item or "tests\\test_record.py" in item
                for item in preflight_errors
            ), preflight_errors
        elif "src/record.py" in replacements.get("write_set", []):
            assert any("写入了其他工作包 W1" in item for item in preflight_errors), preflight_errors
        else:
            assert "W2/L1 写集文件超过 1" in preflight_errors, preflight_errors


def _upstream_state() -> dict:
    package = {"status": "completed", "substages": {key: {"status": "completed"} for key in ("05A", "05B", "05C")}}
    return {
        "stages": {key: {"status": "completed"} for key in ("02", "03", "04A", "04B")},
        "substages": {},
        "packages": {"W1": copy.deepcopy(package), "W2": copy.deepcopy(package)},
        "registry": {"artifacts": [{"artifact_id": "ART-1"}]},
        "upstream_feedback": {},
        "upstream_fingerprints": [],
    }


def test_upstream_fallback_reasons_reuse_other_package_and_budget() -> None:
    state = _upstream_state()
    # 04B falls back to 04A: clears stages/packages/registry, preserves earlier stages and reason.
    issue_04a = {"stage": "04A", "object_id": "W1", "missing": "artifact registry 缺少 C1 依据", "impact": "无法证明跨包交付"}
    routed = _route_upstream(
        state,
        {"source_stage": "04B", "package": "", "upstream_issue": issue_04a},
        {"validation_retries": 2},
    )
    assert routed == {"stop": False, "errors": []}
    assert set(state["stages"]) == {"02", "03"}
    assert state["packages"] == {} and state["registry"] == {}
    assert state["upstream_feedback"][":04A"] == {**issue_04a, "from": "04B", "package": ""}
    # Exact duplicate is stopped before consuming more budget.
    duplicate = _route_upstream(state, {"source_stage": "04B", "package": "", "upstream_issue": issue_04a}, {"validation_retries": 3})
    assert duplicate["stop"] is True
    assert "相同的 upstream_issue 已退回过" in duplicate["errors"][0]
    # A paraphrased request is counted against budget, not silently retried forever.
    paraphrase = {**issue_04a, "missing": "换一种说法的缺失描述", "impact": "换一种说法的阻塞"}
    stopped = _route_upstream(state, {"source_stage": "04B", "package": "", "upstream_issue": paraphrase}, {"validation_retries": 1})
    assert stopped["stop"] is True
    assert stopped["errors"] == ["上游退回预算已用尽"]
    invalid = _route_upstream(_upstream_state(), {"source_stage": "04A", "package": "", "upstream_issue": {**issue_04a, "stage": "04B"}}, {"validation_retries": 2})
    assert invalid["stop"] is True and "非法上游退回" in invalid["errors"][0]

    # Local 05C falls back to its own package 05A only; completed other package stays reused.
    local_state = _upstream_state()
    issue_05a = {"stage": "05A", "object_id": "W2-01", "missing": "验收索引与任务目标不一致", "impact": "无法生成绑定"}
    local = _route_upstream(
        local_state,
        {"source_stage": "05C", "package": "W2", "upstream_issue": issue_05a},
        {"validation_retries": 2},
    )
    assert local == {"stop": False, "errors": []}
    assert local_state["packages"]["W2"]["substages"] == {}
    assert set(local_state["packages"]["W1"]["substages"]) == {"05A", "05B", "05C"}
    assert local_state["upstream_feedback"]["W2:05A"] == {**issue_05a, "from": "05C", "package": "W2"}
    assert local_state["registry"]["artifacts"]
    assert set(local_state["stages"]) == {"02", "03", "04A", "04B"}


def test_patch_rejection_unknown_target_stale_atomic_and_gate_dual_review() -> None:
    snapshot = {
        "plan_version": 1,
        "current_plan_version": 1,
        "planning_protocol": "2.1",
        "snapshot_token": "tok",
        "catalog": [],
    }
    unknown = execute_repair_plan(
        snapshot,
        {
            "base_version": 1,
            "status": "ready",
            "resolutions": [{"opinion_id": "PR-001", "disposition": "拟修复", "rationale": "修复", "evidence": ""}],
            "changes": [
                {
                    "target_id": "TGT-unknown",
                    "object_id": "W2-01",
                    "original_issue": "问题",
                    "change_requirement": "修复",
                    "must_keep": ["保留 W1"],
                }
            ],
            "rechecks": [{"opinion_id": "PR-001", "check": "复核", "expected": "通过"}],
            "blockers": [],
        },
    )
    assert unknown["ok"] is False
    assert unknown["status"] == "rejected"

    # A late PATCH commit cannot overwrite the frozen published state.
    state = {
        "current_plan_version": 1,
        "planning_protocol": "2.1",
        "manifest_digest": "m",
    }
    result = {"status": "completed", "output": {"replacements": {"description": "new"}}}
    frozen = capture_freeze(state)
    assert commit_substage(state, "PATCH", result, frozen, package="W2", object_id="W2-01") is True
    # Simulate freeze moving to a newer plan version while an old response returns.
    state["current_plan_version"] = 2
    stale_result = {"status": "completed", "output": {"replacements": {"description": "stale"}}}
    assert commit_substage(state, "PATCH", stale_result, frozen, package="W2", object_id="W2-01") is False
    assert stale_result.get("stale") is True
    assert len(state["patch_attempts"]) == 1


def _controlled_source(case: dict) -> dict:
    controlled = case["controlled"]
    tasks = {}
    for key, value in controlled.items():
        if str(key).startswith("tasks:"):
            tasks[str(key).split(":", 1)[1]] = value[0] if isinstance(value, list) and value and isinstance(value[0], dict) and "tasks" in value[0] else value
    source = {
        "understanding": controlled["understanding"][0] if isinstance(controlled["understanding"], list) else controlled["understanding"],
        "strategy": controlled["strategy"][0] if isinstance(controlled["strategy"], list) else controlled["strategy"],
        "packages": controlled["packages"][0] if isinstance(controlled["packages"], list) else controlled["packages"],
        "tasks": tasks,
    }
    for review_key in ("product_review", "technical_review"):
        if review_key in controlled:
            value = controlled[review_key]
            source[review_key] = value[0] if isinstance(value, list) else value
    return source


def _adapted_responses(case: dict) -> dict:
    adapted = v21_controlled_payloads(_controlled_source(case), design=DesignDoc.model_validate(case["design"]))
    responses = {
        "planning_v2_understanding": [adapted["understanding"]],
        "planning_v2_strategy": [adapted["strategy"]],
        "planning_v2_packages": [adapted["packages"]],
        "planning_v2_artifacts": [adapted["artifacts"]],
    }
    for code in ("W1", "W2", "W3"):
        responses[f"planning_v2_intents:{code}"] = [adapted[f"intents:{code}"]]
        responses[f"planning_v2_bindings:{code}"] = [adapted[f"bindings:{code}"]]
        responses[f"planning_v2_acceptance:{code}"] = [adapted[f"acceptance:{code}"]]
    return responses


def _pass_review_versions(review: dict, plan_version: int) -> dict:
    out = copy.deepcopy(review)
    out["plan_version"] = plan_version
    out["verdict"] = "pass"
    out["findings"] = []
    for row in out.get("coverage") or []:
        if "status" in row:
            row["status"] = "完整"
        if "conclusion" in row:
            row["conclusion"] = "通过"
    return out


def test_patch_choices_bound_to_target():
    rows = [dict(task_code="L1", outputs=["a.test.js"]), dict(task_code="L2", depends_on=["L1"]),
            dict(task_code="L3", depends_on=["L2"], outputs=["future.test.js"])]
    choices = planner.patch_choices("L2", rows, set(), dict(available_host_commands=["node"],
                                                          allowed_command_prefixes=["node"]))
    assert choices == dict(allowed_dependencies=["L1"], available_files=["a.test.js"],
                           command_candidates=[["node", "--test", "a.test.js"]])


def test_stale_second_patch_preserves_snapshot():
    case = _cases().scenarios()["C05"]
    state = snapshot_from_controlled(_controlled_source(case), design=DesignDoc.model_validate(case["design"]),
                                     acceptance_index=_acceptance_index(), salt="atomic")
    before = copy.deepcopy(state)
    items = [(g, _patch_callable(None, dict(g, base_version=1))) for g in state["catalog"]
             if g["package"] == "W2" and g["substage"] in ("05A", "05C")]
    assert len(items) == 2 and apply_patches(state, items)["ok"]
    items[1][1]["base_digest"] = "0" * 64
    result = apply_patches(state, items)
    assert not result["ok"] and result["snapshot"] == state == before


def test_same_criterion_keeps_previous_behavior():
    previous = [{"from_criterion": "AC-001", "pass_criteria": "保存成功提示"}]
    assert not _acceptance_omits(previous, [dict(previous[0], pass_criteria="重新打开读取")])


def _repair_callable(provider, material: dict) -> dict:
    catalog = material["target_catalog"]
    changes = []
    for substage, requirement in (
        ("05A", "联合修正 W2-01 的 description 与 done，明确保存后重新打开读取真实数据，保留 W1/W3"),
        ("05C", "在 W2-01 验收断言中增加保存后重新打开并读取刚才保存内容的断言，保留原有 from_criterion 顺序"),
    ):
        grant = next(row for row in catalog if row["package"] == "W2" and row["substage"] == substage and row["object_id"] == "W2-01")
        changes.append(
            {
                "target_id": grant["target_id"],
                "object_id": grant["object_id"],
                "original_issue": "W2-01 明确只验证保存成功提示，排除重新打开读取",
                "change_requirement": requirement,
                "must_keep": ["保留 C1", "保留 W1", "保留 W3", "保留原验收索引顺序"],
            }
        )
    return {
        "base_version": 1,
        "status": "ready",
        "resolutions": [
            {"opinion_id": "PR-001", "disposition": "拟修复", "rationale": "补齐 W2-01 重读描述/done 与验收断言", "evidence": "W3-01 页面证据保持不变"}
        ],
        "changes": changes,
        "rechecks": [{"opinion_id": "PR-001", "check": "重新检查 W2-01 描述/done 与验收断言", "expected": "均要求保存后重新打开读取真实数据"}],
        "blockers": [],
    }


def _patch_callable(provider, material: dict) -> dict:
    grant = material
    if grant["substage"] == "05A":
        replacements = {
            "description": "编写测试验证保存后重新打开读取真实记录，并断言重新打开读取保存内容",
            "done": "断言保存后重新打开读取到刚才保存的内容",
        }
    else:
        acceptance = copy.deepcopy(grant["base_row"]["acceptance"])
        acceptance[0]["pass_criteria"] = "断言页面先出现保存成功提示，并在重新打开后读取到刚才保存的内容"
        replacements = {"acceptance": acceptance}
    return {
        "base_version": grant["base_version"],
        "target_id": grant["target_id"],
        "base_digest": grant["base_digest"],
        "replacements": replacements,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["A", "B", "C", "D", "E", "omit"])
async def test_repair_field_matrix(tmp_path, variant):
    cases = _cases().scenarios()
    case = cases["C05" if variant == "omit" else f"C05-{variant}"]
    responses = _adapted_responses(case)
    source = _controlled_source(case if variant != "E" else cases["C05"])
    product, tech = source["product_review"], source["technical_review"]
    if variant == "E":
        product = dict(product, verdict="escalate")
        product["findings"][0].update(counterexample="要求 XML，候选 JSON", minimal_fix="升级合规裁决")
    second = _pass_review_versions(product, 2)
    if variant == "omit":
        second = copy.deepcopy(product)
        second.update(plan_version=2, verdict="escalate")
        second["findings"][0]["counterexample"] = "遗漏保存成功提示"
    responses["planning_v2_06_product"] = [product, second]
    responses["planning_v2_07_technical"] = [tech, _pass_review_versions(tech, 2)]
    fields = set()

    def plan(provider, material):
        if variant == "D":
            assert "重新打开" in str(material["task_context"]["W2-01"])
            assert "页面" in str(material["task_context"]["W3-01"])
            return dict(base_version=1, status="blocked", changes=[], rechecks=[],
                        resolutions=[dict(opinion_id="PR-001", disposition="需裁决",
                                          rationale="W2 重读不足以证明 W3 展示", evidence="缺页面证据")],
                        blockers=[dict(code="08-1", evidence=["W3 页面证据不足"],
                                       impact="无法确认", needed="提供页面证据", owner="产品负责人")])
        result = _repair_callable(provider, material)
        if variant == "A":
            result["changes"] = result["changes"][1:]
        return result

    def patch(provider, material):
        result = _patch_callable(provider, material)
        changes = result["replacements"]
        if variant == "B":
            changes.pop("done", None)
        if variant == "omit" and "acceptance" in changes:
            changes["acceptance"][0]["pass_criteria"] = "断言重新打开后读取到刚才保存的内容"
        fields.update(changes)
        return result

    responses["planning_v2_repair"] = [plan]
    responses["planning_v2_patch:W2"] = [patch]
    app, bench, provider = _app(tmp_path, responses)
    _, session, run = await _seed_planning_v2(app, bench, spec=case["spec"], design=case["design"])
    await discussion_planning.set_planning_protocol(bench, session, "2.1")
    await discussion_planning.prepare_run(bench, session)
    state = run.artifacts["planning_v2"]
    ops = [row["operation"] for row in provider.seen]
    if variant in ("D", "E", "omit"):
        assert not any(g["kind"] == "PLAN基线确认" for g in run.gates)
        if variant == "omit":
            assert state["current_plan_version"] == 2
            assert ops.count("planning_v2_06_product") == 2
        else:
            assert not any("patch" in op for op in ops)
            assert ("planning_v2_repair" in ops) == (variant == "D")
        assert state["status"] == "needs_human", state.get("errors")
    else:
        assert state["status"] == "passed", state.get("errors")
        assert fields == {"A": {"acceptance"}, "B": {"description", "acceptance"},
                          "C": {"description", "done", "acceptance"}}[variant]


@pytest.mark.asyncio
async def test_c05_repair_reuses_w1_w3_and_gate_requires_fresh_dual_review(tmp_path) -> None:
    cases = _cases()
    case = cases.scenarios()["C05"]
    adapted = _adapted_responses(case)
    controlled = case["controlled"]
    product_v1 = controlled["product_review"][0]
    technical_v1 = controlled["technical_review"][0]
    product_v2 = _pass_review_versions(product_v1, 2)
    technical_v2 = _pass_review_versions(technical_v1, 2)
    adapted["planning_v2_06_product"] = [product_v1, product_v2]
    adapted["planning_v2_07_technical"] = [technical_v1, technical_v2]
    adapted["planning_v2_repair"] = [_repair_callable]
    adapted["planning_v2_patch:W2"] = [_patch_callable]

    app, bench, provider = _app(tmp_path, adapted)
    spec = SpecDoc.model_validate(case["spec"])
    design = DesignDoc.model_validate(case["design"])
    _client, session, run = await _seed_planning_v2(app, bench, spec=spec.model_dump(), design=design.model_dump())
    await discussion_planning.set_planning_protocol(bench, session, "2.1")
    await discussion_planning.prepare_run(bench, session)
    state = run.artifacts["planning_v2"]
    assert state["status"] == "passed", state.get("message")
    assert state["current_plan_version"] == 2
    version2 = state["versions"]["2"]
    assert version2["packages"]["W1"]["reused"] is True
    assert version2["packages"]["W3"]["reused"] is True
    assert version2.get("reused_packages") == ["W1", "W3"]
    repair_info = version2.get("repair") or state.get("repair") or {}
    assert repair_info.get("patch_packages") == ["W2"]
    assert repair_info.get("generation_packages") == []
    for code in ("W1", "W3"):
        assert hash_artifact(version2["packages"][code]["output"]) == hash_artifact(state["versions"]["1"]["packages"][code]["output"])
        assert version2["packages"][code]["substages"] == state["versions"]["1"]["packages"][code]["substages"] if "substages" in version2["packages"][code] else True
    calls = [(item["operation"], item["material"]) for item in provider.seen]
    patch_calls = [material for operation, material in calls if operation == "planning_v2_patch:W2"]
    assert len(patch_calls) == 2
    assert "command_candidates" in patch_calls[-1]
    reviews = [m for op, m in calls if op in ("planning_v2_06_product", "planning_v2_07_technical")
               and m["plan_version"] == 2]
    assert len(reviews) == 2
    for request in patch_calls + reviews:
        behavior = request["behavior_requirements"]["W2-01"]
        assert "保存成功" in str(behavior["previous_acceptance"])
        assert "重新打开" in str(behavior["changes"])
    assert [item["substage"] for item in patch_calls] == ["05A", "05C"]
    assert len([operation for operation, _m in calls if operation.startswith("planning_v2_intents:")]) == 3
    assert len([operation for operation, _m in calls if operation.startswith("planning_v2_acceptance:")]) == 3
    assert len([operation for operation, _m in calls if operation.startswith("planning_v2_bindings:")]) == 3
    w2_intent = version2["packages"]["W2"]["output"]["tasks"][0]
    assert "重新打开" in w2_intent["description"]
    assert "重新打开" in w2_intent["acceptance"][0]["pass_criteria"]
    annotations = state.get("task_annotations") or version2.get("task_annotations") or {}
    assert "重新打开" in annotations["W2-01"]["done"]
    assert version2["reviews"]["product"]["output"]["plan_version"] == 2
    assert version2["reviews"]["technical"]["output"]["plan_version"] == 2
    gate = run.gates[-1]
    assert gate["kind"] == "PLAN基线确认" and gate["status"] == "pending"

    # Approved PLAN gate rejects missing/stale review or changed frozen supplemental prompt.
    v2.validate_plan_gate_for_approval(run, gate)
    manifest = state["manifest"]["prompt_versions"]
    original_supp = manifest["06"].get("supplement_sha256")
    assert original_supp and original_supp == load_prompt_bundle_v21().versions["06"]["supplement_sha256"]
    manifest["06"]["supplement_sha256"] = "0" * 64
    with pytest.raises(v2.ValidationFailed, match="评审补充提示词 06"):
        v2.validate_plan_gate_for_approval(run, gate)
    manifest["06"]["supplement_sha256"] = original_supp
    stale_review = copy.deepcopy(state["reviews"]["product"])
    state["reviews"]["product"]["output"]["plan_version"] = 1
    with pytest.raises(v2.ValidationFailed, match="旧计划版本"):
        v2.validate_plan_gate_for_approval(run, gate)
    state["reviews"]["product"] = stale_review
    saved_technical = state["reviews"].pop("technical")
    with pytest.raises(v2.ValidationFailed, match="技术评审未通过或缺失"):
        v2.validate_plan_gate_for_approval(run, gate)
    state["reviews"]["technical"] = saved_technical
    manifest["06"]["sha256"] = "1" * 64
    with pytest.raises(v2.ValidationFailed, match="提示词版本 06"):
        v2.validate_plan_gate_for_approval(run, gate)


def _generic_repair(provider, material: dict) -> dict:
    result = _repair_callable(provider, material)
    opinion_ids = sorted((material.get("review_opinions") or {}).keys())
    assert opinion_ids
    result["resolutions"] = [
        {
            "opinion_id": opinion_id,
            "disposition": "拟修复",
            "rationale": "补齐 W2-01 保存提示与页面重新打开读取证据，保留既有成功提示",
            "evidence": "W1/W3 保持不变",
        }
        for opinion_id in opinion_ids
    ]
    result["rechecks"] = [
        {
            "opinion_id": opinion_id,
            "check": "复查 W2-01 描述/done 与验收断言同时覆盖保存成功提示和重新打开读取",
            "expected": "测试在缺少页面重开读取或丢失保存成功提示时失败",
        }
        for opinion_id in opinion_ids
    ]
    return result


@pytest.mark.asyncio
async def test_review_distinguishes_reload_from_module_reread(tmp_path) -> None:
    case = _cases().scenarios()["C05"]
    spec = SpecDoc.model_validate(case["spec"])
    design = DesignDoc.model_validate(case["design"])

    def responses_for(mode: str) -> dict:
        adapted = _adapted_responses(case)
        task = adapted["planning_v2_intents:W2"][0]["tasks"][0]
        task["description"] = "仅在同一内存实例重新读取刚保存的记录，不重新打开页面或验证持久化"
        task["done"] = "同一内存实例重读返回保存值；页面重新打开未验证"
        check = adapted["planning_v2_acceptance:W2"][0]["checks"][0]["acceptance"][0]
        check["pass_criteria"] = "断言同一内存实例重新读取到保存记录，保留保存成功提示，不验证页面重新打开"
        product_v1 = copy.deepcopy(case["controlled"]["product_review"][0])
        product_v1["findings"][0]["counterexample"] = (
            "W2-01 只在同一内存实例重读；页面重新打开后读不到真实持久化数据时测试仍会通过。"
        )
        product_v1["findings"][0]["minimal_fix"] = (
            "W2-01 增加保存后重新打开页面读取真实记录，同时保留保存成功提示断言。"
        )
        technical_v1 = copy.deepcopy(case["controlled"]["technical_review"][0])
        if mode == "product":
            technical_v1 = _pass_review_versions(technical_v1, 1)
        else:
            product_v1 = _pass_review_versions(product_v1, 1)
            technical_v1["plan_version"] = 1
            technical_v1["verdict"] = "revise"
            technical_v1["findings"] = [
                {
                    "id": "TR-001",
                    "severity": "blocking",
                    "source": "W2-01 的验证证据与页面重开要求不一致",
                    "task_codes": ["W2-01"],
                    "failure_condition": "实现只做同一内存实例重读，页面重新打开后读不到持久化数据时测试仍通过",
                    "impact": "页面重新打开读取新值的验收未被自动化断言证明",
                    "minimal_fix": "W2-01 驱动页面重新打开读取同一持久化存储，并保留保存成功提示断言",
                    "recheck": "移除页面重新打开读取或持久化断言后测试必须失败",
                }
            ]
        product_v2 = _pass_review_versions(product_v1, 2)
        technical_v2 = _pass_review_versions(technical_v1, 2)
        adapted["planning_v2_06_product"] = [product_v1, product_v2]
        adapted["planning_v2_07_technical"] = [technical_v1, technical_v2]
        adapted["planning_v2_repair"] = [_generic_repair]
        adapted["planning_v2_patch:W2"] = [_patch_callable]
        return adapted

    for mode in ("product", "technical"):
        folder = tmp_path / mode
        folder.mkdir()
        app, bench, provider = _app(folder, responses_for(mode))
        _client, session, run = await _seed_planning_v2(
            app, bench, spec=spec.model_dump(), design=design.model_dump()
        )
        await discussion_planning.set_planning_protocol(bench, session, "2.1")
        await discussion_planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors") or state.get("message")
        assert state["current_plan_version"] == 2
        assert not run.tasks
        plan_gates = [gate for gate in run.gates if gate.get("kind") == "PLAN基线确认"]
        assert [((gate.get("payload") or {}).get("plan_version")) for gate in plan_gates] == [2]
        assert all(gate.get("status") == "pending" for gate in plan_gates)
        calls = [(item["operation"], item["material"]) for item in provider.seen]
        reviews_v1 = {
            op: material
            for op, material in calls
            if op in ("planning_v2_06_product", "planning_v2_07_technical")
            and material.get("plan_version") == 1
        }
        reviews_v2 = {
            op: material
            for op, material in calls
            if op in ("planning_v2_06_product", "planning_v2_07_technical")
            and material.get("plan_version") == 2
        }
        assert set(reviews_v1) == {"planning_v2_06_product", "planning_v2_07_technical"}
        assert set(reviews_v2) == {"planning_v2_06_product", "planning_v2_07_technical"}
        v1_reviews = state["versions"]["1"]["reviews"]
        if mode == "product":
            assert v1_reviews["product"]["output"]["verdict"] == "revise"
            assert v1_reviews["technical"]["output"]["verdict"] == "pass"
        else:
            assert v1_reviews["product"]["output"]["verdict"] == "pass"
            assert v1_reviews["technical"]["output"]["verdict"] == "revise"
        for material in list(reviews_v1.values()) + list(reviews_v2.values()):
            acceptance = {row["index"]: row for row in material["acceptance_index"]}
            assert "保存后页面显示成功提示" in acceptance["AC-001"]["text"]
            assert "重新打开仍看到刚才保存的内容" in acceptance["AC-002"]["text"]
            task = next(row for row in material["task_graph"]["tasks"] if row["code"] == "W2-01")
            assert material["verification_context"]["W1"]["owned_indexes"] == ["AC-001", "AC-002"]
            assert material["verification_context"]["W2"]["owned_indexes"] == []
            assert material["verification_context"]["W2"]["supporting_indexes"] == ["AC-001", "AC-002"]
            assert material["task_verification_context"]["W2-01"] == {
                "related_indexes": ["AC-001", "AC-002"],
                "owned_indexes": [],
                "supporting_indexes": ["AC-001", "AC-002"],
            }
            assert "重新打开读取到刚才保存的内容" in material["verification_context"]["W2"]["verification_by_index"]["AC-002"][0]["expected_result"]
            assert task["description"]
        for material in reviews_v1.values():
            task = next(row for row in material["task_graph"]["tasks"] if row["code"] == "W2-01")
            assert "同一内存实例" in task["description"]
            assert "不验证页面重新打开" in task["acceptance"][0]["pass_criteria"]
            assert "同一内存实例" in material["task_annotations"]["W2-01"]["done"]
        for material in reviews_v2.values():
            behavior = material["behavior_requirements"]["W2-01"]
            assert "保存成功" in str(behavior["previous_acceptance"])
            assert "重新打开" in str(behavior["changes"])
            task = next(row for row in material["task_graph"]["tasks"] if row["code"] == "W2-01")
            assert "重新打开" in task["description"]
            criteria = task["acceptance"][0]["pass_criteria"]
            assert "保存成功提示" in criteria and "重新打开" in criteria
            assert "重新打开" in material["task_annotations"]["W2-01"]["done"]
            assert "tests/test_record.py" in material["available_files_by_task"]["W2-01"]
            assert any(
                "tests/test_record.py" in part
                for command in material["command_candidates_by_task"]["W2-01"]
                for part in command
            )


@pytest.mark.asyncio
async def test_repair_recomputes_verification_for_current_binding(tmp_path) -> None:
    case = _cases().scenarios()["C05"]
    spec = SpecDoc.model_validate(case["spec"])
    design = DesignDoc.model_validate(case["design"])
    old_path = "tests/test_record.py"
    new_path = "tests/test_record_reopen.py"
    adapted = _adapted_responses(case)
    product_v1 = copy.deepcopy(case["controlled"]["product_review"][0])
    technical_v1 = _pass_review_versions(case["controlled"]["technical_review"][0], 1)
    adapted["planning_v2_06_product"] = [product_v1, _pass_review_versions(product_v1, 2)]
    adapted["planning_v2_07_technical"] = [technical_v1, _pass_review_versions(technical_v1, 2)]

    def repair(provider, material: dict) -> dict:
        changes = []
        for substage, requirement in (
            ("05B", f"把 W2-01 的测试输出从 {old_path} 改为 {new_path}，保留 W1 消费关系"),
            ("05C", f"把 W2-01 验收命令改为 {new_path}，同时保留保存成功提示和页面重新打开读取"),
        ):
            grant = next(
                row
                for row in material["target_catalog"]
                if row["package"] == "W2" and row["substage"] == substage and row["object_id"] == "W2-01"
            )
            changes.append(
                {
                    "target_id": grant["target_id"],
                    "object_id": grant["object_id"],
                    "original_issue": "W2-01 验收入口与重新打开验证不一致",
                    "change_requirement": requirement,
                    "must_keep": ["保留 C1", "保留 W1", "保留 W3", "保留保存成功提示"],
                }
            )
        return {
            "base_version": 1,
            "status": "ready",
            "resolutions": [
                {
                    "opinion_id": "PR-001",
                    "disposition": "拟修复",
                    "rationale": "绑定改到新的重开测试入口并同步更新验收命令",
                    "evidence": "W1/W3 证据保持不变",
                }
            ],
            "changes": changes,
            "rechecks": [
                {
                    "opinion_id": "PR-001",
                    "check": "复查 W2-01 当前绑定和验收命令",
                    "expected": "只使用新的重开测试入口且同时保留保存成功提示",
                }
            ],
            "blockers": [],
        }

    def patch(provider, material: dict) -> dict:
        if material["substage"] == "05B":
            replacements = {"write_set": [new_path], "outputs": [new_path]}
        else:
            acceptance = copy.deepcopy(material["base_row"]["acceptance"])
            acceptance[0]["cmd"] = ["python", "-m", "pytest", "-q", new_path]
            acceptance[0]["pass_criteria"] = "断言页面先出现保存成功提示，并在重新打开后读取到刚才保存的内容"
            replacements = {"acceptance": acceptance}
        return {
            "base_version": material["base_version"],
            "target_id": material["target_id"],
            "base_digest": material["base_digest"],
            "replacements": replacements,
        }

    adapted["planning_v2_repair"] = [repair]
    adapted["planning_v2_patch:W2"] = [patch]
    app, bench, provider = _app(tmp_path, adapted)
    _client, session, run = await _seed_planning_v2(
        app, bench, spec=spec.model_dump(), design=design.model_dump()
    )
    await discussion_planning.set_planning_protocol(bench, session, "2.1")
    await discussion_planning.prepare_run(bench, session)
    state = run.artifacts["planning_v2"]
    assert state["status"] == "passed", state.get("errors") or state.get("message")
    assert state["current_plan_version"] == 2
    assert not run.tasks
    gate = run.gates[-1]
    assert gate["kind"] == "PLAN基线确认" and gate["status"] == "pending"
    calls = [(item["operation"], item["material"]) for item in provider.seen]
    patch_calls = [material for operation, material in calls if operation == "planning_v2_patch:W2"]
    assert [material["substage"] for material in patch_calls] == ["05B", "05C"]
    choices = patch_calls[1]
    assert old_path not in choices["available_files"]
    assert new_path in choices["available_files"]
    assert ["python", "-m", "pytest", "-q", new_path] in choices["command_candidates"]
    reviews = [
        material
        for operation, material in calls
        if operation in ("planning_v2_06_product", "planning_v2_07_technical")
        and material.get("plan_version") == 2
    ]
    assert len(reviews) == 2
    for material in reviews:
        assert old_path not in material["available_files_by_task"]["W2-01"]
        assert new_path in material["available_files_by_task"]["W2-01"]
        assert ["python", "-m", "pytest", "-q", new_path] in material["command_candidates_by_task"]["W2-01"]
        assert not any(
            old_path in str(part)
            for command in material["command_candidates_by_task"]["W2-01"]
            for part in command
        )
        task = next(row for row in material["task_graph"]["tasks"] if row["code"] == "W2-01")
        assert new_path in task["outputs"] and old_path not in task["outputs"]

    snapshot = snapshot_from_controlled(
        _controlled_source(case),
        design=design,
        acceptance_index=_acceptance_index(),
        salt="atomic-binding",
    )
    before = copy.deepcopy(snapshot)
    items = [
        (grant, patch(None, dict(grant, base_version=1)))
        for grant in snapshot["catalog"]
        if grant["package"] == "W2" and grant["substage"] in ("05B", "05C")
    ]
    assert len(items) == 2 and apply_patches(snapshot, items)["ok"]
    items[1][1]["base_digest"] = "0" * 64
    stale = apply_patches(snapshot, items)
    assert stale["ok"] is False and stale["snapshot"] == before
