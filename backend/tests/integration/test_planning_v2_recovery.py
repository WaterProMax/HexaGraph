"""Planning v2 structured-output recovery and diagnostics (Class D scenarios)."""

from __future__ import annotations

import asyncio

import pytest

from app.discussion import planning, planning_v2
from app.llm.types import LLMResult
from tests.integration.test_planning_v2 import (
    _app,
    _normal_responses,
    _packages,
    _seed_planning_v2,
    _strategy,
    _technical_review,
    _understanding,
)


def _stage_seen(provider, key: str) -> list[dict]:
    return [item for item in provider.seen if item["key"] == key]


@pytest.mark.asyncio
async def test_enum_error_retry_includes_allowed_values_actual_value_previous_output(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _strategy()
    invalid["baseline"]["items"] = [
        {
            "item": "记录存储模块",
            "category": "组件",
            "evidence": "仓库未授权，模块存在性待核实",
            "disposition": "待核实",
        }
    ]
    responses["planning_v2_strategy"] = [invalid, _strategy()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_strategy")
        assert len(calls) == 2
        assert "previous_output" not in calls[0]["material"]
        assert calls[0]["material"]["validation_feedback"] == []
        feedback = calls[1]["material"]["validation_feedback"]
        joined = "\n".join(feedback)
        assert "baseline.items.0.category" in joined
        assert '"error_type":"literal_error"' in joined
        assert '"actual_value":"组件"' in joined
        assert '"allowed_values":["入口","模块","依赖配置","测试入口","约定","其他"]' in joined
        assert "previous_output" in calls[1]["material"]
        assert calls[1]["material"]["previous_output"]["baseline"]["items"][0]["category"] == "组件"
        stage = state["stages"]["03"]
        assert stage["status"] == "completed"
        assert stage["attempts"] == 2 and stage["retries"] == 1
        assert [row["validation_result"] for row in stage["diagnostics"]] == [
            "invalid_structure",
            "passed",
        ]
        first = stage["diagnostics"][0]
        assert first["error_type"] == "literal_error"
        assert first["field_path"] == "baseline.items.0.category"
        assert first["issues"][0]["actual_value"] == "组件"
        assert first["issues"][0]["allowed_values"][0] == "入口"
        assert first["issues"][0]["instruction"]
        assert first["prompt_versions"]["03"]["sha256"]
        assert first["model"]
        assert first["feedback_sent"] == []
        assert stage["repeat_detected"] is False
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_missing_required_field_retry_recovers_and_preserves_other_content(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _packages()
    del invalid["work_packages"][0]["title"]
    responses["planning_v2_packages"] = [invalid, _packages()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_packages")
        assert len(calls) == 2
        feedback = "\n".join(calls[1]["material"]["validation_feedback"])
        assert "work_packages.0.title" in feedback
        assert '"error_type":"missing"' in feedback
        assert '"required_fields":["code","title","module"]' in feedback
        assert "补充缺失的必填字段" in feedback
        assert calls[1]["material"]["previous_output"]["work_packages"][1]["title"] == "记录测试"
        diag = state["stages"]["04"]["diagnostics"][0]
        assert diag["error_type"] == "missing"
        assert diag["issues"][0]["required_fields"] == ["code", "title", "module"]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_array_type_confusion_retry_recovers(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _packages()
    invalid["work_packages"] = invalid["work_packages"][0]
    responses["planning_v2_packages"] = [invalid, _packages()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_packages")
        feedback = "\n".join(calls[1]["material"]["validation_feedback"])
        assert "work_packages" in feedback
        assert "JSON 数组" in feedback
        diag = state["stages"]["04"]["diagnostics"][0]
        assert diag["field_path"] == "work_packages"
        assert diag["error_type"] in {"list_type", "model_type", "model_attributes_type"}
        assert diag["issues"][0]["instruction"]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_extra_field_feedback_lists_allowed_fields_and_recovers(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _strategy()
    invalid["unexpected_hint"] = "should be rejected"
    responses["planning_v2_strategy"] = [invalid, _strategy()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_strategy")
        feedback = "\n".join(calls[1]["material"]["validation_feedback"])
        assert "unexpected_hint" in feedback
        assert '"error_type":"extra_forbidden"' in feedback
        assert '"allowed_fields":' in feedback
        assert "删除 schema 不允许的额外字段" in feedback
        diag = state["stages"]["03"]["diagnostics"][0]
        assert diag["error_type"] == "extra_forbidden"
        assert "status" in diag["issues"][0]["allowed_fields"]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_invalid_module_and_duplicate_acceptance_business_errors_are_recoverable(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _understanding()
    invalid["coverage"][0]["module"] = "M9"
    invalid["coverage"][1]["acceptance_index"] = "AC-001"
    responses["planning_v2_understanding"] = [invalid, _understanding()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_understanding")
        assert len(calls) == 2
        feedback = "\n".join(calls[1]["material"]["validation_feedback"])
        assert "M9" in feedback and "不存在的设计模块" in feedback
        assert "验收索引重复核对: AC-001" in feedback
        assert "AC-002" in feedback
        assert "previous_output" in calls[1]["material"]
        stage = state["stages"]["02"]
        assert stage["attempts"] == 2 and stage["retries"] == 1
        assert stage["format_retries"] == 0 and stage["validation_retries"] == 1
        assert stage["diagnostics"][0]["validation_result"] == "validation_failed"
        assert stage["diagnostics"][0]["error_type"] == "business_validation"
        assert stage["diagnostics"][1]["validation_result"] == "passed"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_multiple_distinct_schema_errors_reported_together_with_bounded_diagnostics(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _packages()
    del invalid["work_packages"][0]["title"]
    invalid["work_packages"][1]["code"] = 123
    invalid["work_packages"][2]["sources"] = "F1"
    responses["planning_v2_packages"] = [invalid, _packages()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_packages")
        feedback_items = calls[1]["material"]["validation_feedback"]
        joined = "\n".join(feedback_items)
        assert "work_packages.0.title" in joined
        assert "work_packages.1.code" in joined
        assert "work_packages.2.sources" in joined
        diag = state["stages"]["04"]["diagnostics"][0]
        assert diag["error_type"] == "multiple_schema_errors"
        assert len(diag["field_paths"]) >= 3
        assert len(diag["issues"]) >= 3
        assert len(diag["feedback_sent"]) <= 20
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_repeated_same_error_is_detected_and_fails_at_budget_without_downstream(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _packages()
    del invalid["work_packages"][0]["title"]
    responses["planning_v2_packages"] = [invalid]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "failed"
        assert state["blocked_stage"] == "04"
        stage = state["stages"]["04"]
        assert stage["failed_reason"] == "invalid_structure"
        assert stage["attempts"] == 3 and stage["retries"] == 2
        assert stage["format_retries"] == 3
        assert stage["repeat_detected"] is True
        assert [row["repeat_count"] for row in stage["diagnostics"]] == [1, 2, 3]
        assert [row["repeated_error"] for row in stage["diagnostics"]] == [False, True, True]
        assert "work_packages.0.title" in "；".join(stage["errors"])
        assert "missing" in "；".join(stage["errors"])
        calls = _stage_seen(provider, "planning_v2_packages")
        assert len(calls) == 3
        assert "previous_output" in calls[1]["material"]
        assert "previous_output" in calls[2]["material"]
        assert "再次出现与上一次相同的校验错误" in "\n".join(calls[2]["material"]["validation_feedback"])
        assert not _stage_seen(provider, "planning_v2_tasks:W1")
        assert not _stage_seen(provider, "planning_v2_06_product")
        assert not any(gate.get("kind") == "PLAN基线确认" for gate in run.gates)
        assert state["reviews"] == {}
        assert state["program_validation"]["ok"] is False
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_invalid_json_incomplete_output_then_retry_recovers_with_previous_excerpt(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_understanding"] = [
        LLMResult(text='```json\n{"status": "ready", "goal": "截断', finish_reason="stop"),
        _understanding(),
    ]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_understanding")
        assert len(calls) == 2
        assert "previous_output" in calls[1]["material"]
        assert "截断" in str(calls[1]["material"]["previous_output"])
        assert "JSON 对象" in "\n".join(calls[1]["material"]["validation_feedback"])
        stage = state["stages"]["02"]
        assert stage["diagnostics"][0]["error_type"] == "invalid_json"
        assert stage["diagnostics"][0]["validation_result"] == "invalid_structure"
        assert stage["diagnostics"][1]["validation_result"] == "passed"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_invalid_json_always_fails_bounded_as_failed_not_business_blocked(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_understanding"] = [LLMResult(text="{not valid json")]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "failed"
        assert state["blocked_stage"] == "02"
        stage = state["stages"]["02"]
        assert stage["failed_reason"] == "invalid_structure"
        assert stage["attempts"] == 3 and stage["retries"] == 2
        assert all(row["validation_result"] == "invalid_structure" for row in stage["diagnostics"])
        assert all(row["error_type"] == "invalid_json" for row in stage["diagnostics"])
        assert not _stage_seen(provider, "planning_v2_strategy")
        assert not any(gate.get("kind") == "PLAN基线确认" for gate in run.gates)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_business_rule_always_fails_is_bounded_and_stops_downstream(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _understanding()
    invalid["coverage"] = []
    responses["planning_v2_understanding"] = [invalid]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "failed"
        assert state["blocked_stage"] == "02"
        stage = state["stages"]["02"]
        assert stage["failed_reason"] == "validation_failed"
        assert stage["attempts"] == 3 and stage["retries"] == 2
        assert stage["validation_retries"] == 3
        assert stage["repeat_detected"] is True
        assert len(stage["diagnostics"]) == 3
        assert all(row["validation_result"] == "validation_failed" for row in stage["diagnostics"])
        assert stage["diagnostics"][0]["repeated_error"] is False
        assert stage["diagnostics"][1]["repeated_error"] is True
        assert stage["diagnostics"][2]["repeated_error"] is True
        assert "coverage 为空" in "；".join(stage["errors"])
        assert not _stage_seen(provider, "planning_v2_strategy")
        assert run.artifacts.get("plan") is None
        assert not any(gate.get("kind") == "PLAN基线确认" for gate in run.gates)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_transport_timeout_is_failed_with_transport_diagnostic_not_business_blocked(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_understanding"] = [asyncio.TimeoutError("模型请求超时")]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "failed"
        assert state["blocked_stage"] == "02"
        stage = state["stages"]["02"]
        assert stage["attempts"] == 1 and stage["retries"] == 0
        assert stage["format_retries"] == 0 and stage["validation_retries"] == 0
        assert len(stage["diagnostics"]) == 1
        diag = stage["diagnostics"][0]
        assert diag["validation_result"] == "transport_error"
        assert diag["error_type"]
        assert "调用失败" in "；".join(stage["errors"])
        assert not _stage_seen(provider, "planning_v2_strategy")
        assert not any(gate.get("kind") == "PLAN基线确认" for gate in run.gates)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_technical_review_category_enum_is_strict_and_recoverable(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _technical_review()
    invalid["coverage"][0]["category"] = "随便写的类别"
    responses["planning_v2_07_technical"] = [invalid, _technical_review()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_07_technical")
        assert len(calls) == 2
        feedback = "\n".join(calls[1]["material"]["validation_feedback"])
        assert "coverage.0.category" in feedback
        assert '"error_type":"literal_error"' in feedback
        assert '"actual_value":"随便写的类别"' in feedback
        assert all(
            value in feedback
            for value in ("关键依赖", "共享资源", "接口一致性", "验收可执行性", "集成与交付路径")
        )
        review = state["reviews"]["technical"]
        assert review["status"] == "completed"
        assert review["diagnostics"][0]["error_type"] == "literal_error"
        assert review["diagnostics"][1]["validation_result"] == "passed"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_stage_version_change_during_call_discards_stale_result(tmp_path) -> None:
    responses = _normal_responses()
    holder: dict = {}

    def mutate_version(_provider, material):
        state = holder["run"].artifacts["planning_v2"]
        state["current_plan_version"] = 2
        state["stages"] = {
            "02": {
                "status": "completed",
                "stage": "02",
                "input_version": 2,
                "output": {"goal": "新版本结果", "status": "ready"},
            }
        }
        return _understanding()

    responses["planning_v2_understanding"] = [mutate_version]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    holder["run"] = run
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["current_plan_version"] == 2
        assert state["stages"]["02"]["output"] == {"goal": "新版本结果", "status": "ready"}
        assert state["stages"]["02"]["input_version"] == 2
        assert not _stage_seen(provider, "planning_v2_strategy")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_feedback_redacts_secrets_and_bounds_previous_output(tmp_path) -> None:
    responses = _normal_responses()
    secret = "sk-verysecretvalue1234567890"
    invalid = _strategy()
    invalid["baseline"]["items"] = [
        {
            "item": f"敏感配置 {secret}",
            "category": secret,
            "evidence": "x" * 5000,
            "disposition": "待核实",
        }
    ]
    responses["planning_v2_strategy"] = [invalid, _strategy()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_strategy")
        assert len(calls) == 2
        feedback = "\n".join(calls[1]["material"]["validation_feedback"])
        previous_text = str(calls[1]["material"].get("previous_output"))
        diag = state["stages"]["03"]["diagnostics"][0]
        persisted = planning_v2._safe_previous_output(diag)
        assert secret not in feedback
        assert secret not in previous_text
        assert secret not in persisted
        assert len(previous_text) <= 13000
        assert len(json_dumps(diag)) < 20000
    finally:
        await client.aclose()


def json_dumps(value) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, default=str)


def test_authorized_repo_evidence_ignores_quoted_config_values_and_function_pairs() -> None:
    from app.schemas.docs import DesignDoc, SpecDoc
    from app.schemas.planning_v2 import StrategyOutput
    from tests.integration.test_planning_v2 import DESIGN, SPEC

    spec = SpecDoc.model_validate(SPEC)
    design = DesignDoc.model_validate(DESIGN)
    acceptance_index = [
        {"index": "AC-001", "requirement_code": "F1", "manual": False},
        {"index": "AC-002", "requirement_code": "F1", "manual": False},
    ]
    strategy = _strategy()
    strategy["baseline"] = {
        "project_state": "已有",
        "notes": "授权仓库包含已有入口与配置，持久化文件是配置值而非已存在文件",
        "items": [
            {
                "item": "app/config.py",
                "category": "依赖配置",
                "evidence": "repo: app/config.py defines STORAGE_PATH = 'data/records.json'；字段 repository_evidence.files 列出已授权路径",
                "disposition": "可直接复用",
            },
            {
                "item": "app/services/store.py",
                "category": "模块",
                "evidence": "repo: app/services/store.py has save_record/list_records over dict",
                "disposition": "需修改",
            },
        ],
    }
    evidence = {"authorized": True, "files": ["app/config.py", "app/services/store.py"], "evidence": []}
    assert (
        planning_v2.validate_strategy(
            StrategyOutput.model_validate(strategy),
            acceptance_index=acceptance_index,
            spec=spec,
            design=design,
            repository_evidence=evidence,
        )
        == []
    )

    fabricated = StrategyOutput.model_validate(strategy)
    fabricated.baseline.items[0].evidence = "repo: src/secret_impl.py implements this"
    errors = planning_v2.validate_strategy(
        fabricated,
        acceptance_index=acceptance_index,
        spec=spec,
        design=design,
        repository_evidence=evidence,
    )
    assert any("src/secret_impl.py" in error and "授权证据中不存在" in error for error in errors)


@pytest.mark.asyncio
async def test_business_validation_feedback_is_actionable_and_groups_duplicate_acceptance(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _packages()
    invalid["work_packages"][0]["sources"] = ["DESIGN: M1"]
    invalid["work_packages"][1]["sources"] = ["SPEC: F1, F2"]
    invalid["assignments"][2]["acceptance_indexes"] = ["AC-002"]
    responses["planning_v2_packages"] = [invalid, _packages()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_packages")
        assert len(calls) == 2
        feedback = "\n".join(calls[1]["material"]["validation_feedback"])
        assert "work_packages[0].sources" in feedback
        assert "只填写一个真实编号" in feedback
        assert "SPEC:/DESIGN:" in feedback
        assert "AC-002" in feedback
        assert "W1@assignments[0].acceptance_indexes" in feedback
        assert "W3@assignments[2].acceptance_indexes" in feedback
        assert "从上述非最终负责包的 assignments[位置].acceptance_indexes 中删除该 AC" in feedback
        assert "当前归属：" in feedback
        assert "若 W1 是最终负责包" in feedback
        assert "若 W3 是最终负责包" in feedback
        assert "acceptance_indexes=[]" in feedback
        assert feedback.count("重复指定") == 1
        stage = state["stages"]["04"]
        assert stage["attempts"] == 2 and stage["retries"] == 1
        assert stage["diagnostics"][0]["issues"][0]["field_path"] == "work_packages[0].sources"
        assert stage["diagnostics"][0]["feedback_sent"] == []
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_task_source_error_explains_ac_and_package_codes_are_not_sources(tmp_path) -> None:
    from tests.integration.test_planning_v2 import _task_outputs

    responses = _normal_responses()
    invalid = _task_outputs()["W3"]
    invalid["tasks"][0]["sources"] = ["AC-007", "W3"]
    responses["planning_v2_tasks:W3"] = [invalid, _task_outputs()["W3"]]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_tasks:W3")
        assert len(calls) == 2
        feedback = "\n".join(calls[1]["material"]["validation_feedback"])
        assert "来源不存在: AC-007" in feedback
        assert "不能填写验收编号 AC-xxx、工作包编号 W..." in feedback
        assert "tasks[0].sources" in feedback
    finally:
        await client.aclose()


def test_understanding_module_error_reports_field_path_and_available_modules() -> None:
    from app.schemas.docs import DesignDoc, SpecDoc
    from app.schemas.planning_v2 import UnderstandingOutput
    from tests.integration.test_planning_v2 import DESIGN, SPEC, _understanding

    understanding = _understanding()
    understanding["coverage"][0]["module"] = "M1,M2"
    errors = planning_v2.validate_understanding(
        UnderstandingOutput.model_validate(understanding),
        acceptance_index=[{"index": "AC-001", "requirement_code": "F1", "requirement_kind": "功能"}],
        spec=SpecDoc.model_validate(SPEC),
        design=DesignDoc.model_validate(DESIGN),
    )
    joined = "\n".join(errors)
    assert "coverage[0].module" in joined
    assert "只能填写一个已存在的设计模块编号" in joined
    assert "M1" in joined and "M2" in joined


def test_planning_task_schema_advertises_one_point_constraint() -> None:
    from app.schemas.planning_v2 import PlanningTask

    schema = PlanningTask.model_json_schema()
    points = schema["properties"]["points"]
    assert points.get("const") == 1 or points.get("enum") == [1]
    invalid = {"points": 2}
    with pytest.raises(Exception) as exc_info:
        PlanningTask.model_validate(
            {
                "code": "L1",
                "title": "实现记录保存",
                "parent": "",
                "kind": "impl",
                "module": "M1",
                "sources": ["F1"],
                "description": "实现保存行为",
                "inputs": [],
                "write_set": ["src/record.py"],
                "outputs": ["src/record.py"],
                "acceptance": [{"cmd": ["node", "--check", "src/record.py"], "pass_criteria": "通过", "from_criterion": "AC-001"}],
                "depends_on": [],
                **invalid,
                "priority": "P0",
                "role": "coder",
            }
        )
    assert "1" in str(exc_info.value)


def test_stage05_rejects_validation_errors_disguised_as_blockers_and_accepts_capacity_block() -> None:
    from app.schemas.docs import DesignDoc, SpecDoc, WorkPackage
    from app.schemas.planning_v2 import PackageTasksOutput
    from tests.integration.test_planning_v2 import DESIGN, SPEC, _wps

    packages = [WorkPackage.model_validate(item) for item in _wps()]
    blocker = {
        "code": "W1-01-invalid-cmd",
        "evidence": ["outputs path src/record.py 未包含在 write_set 中；cmd 含禁用字符 ;"],
        "impact": "任务拆解未完成",
        "needed": "人工重写任务",
        "owner": "Bot-M1",
    }
    fake = PackageTasksOutput.model_validate(
        {"status": "blocked", "blockers": [blocker], "tasks": [], "depends_on_packages": [], "handoffs": []}
    )
    errors = "\n".join(
        planning_v2.validate_package_tasks(
            packages[0],
            fake,
            all_packages=packages,
            spec=SpecDoc.model_validate(SPEC),
            design=DesignDoc.model_validate(DESIGN),
            acceptance_index=[{"index": "AC-001", "requirement_code": "F1"}],
            extra_sources=set(),
        )
    )
    assert "只能用于真实的任务数超过批次/容量预算" in errors
    assert "不得把字段、路径、sources、验收命令、handoff 或格式校验错误改写成业务 blockers" in errors
    assert "status=ready" in errors

    capacity_block = PackageTasksOutput.model_validate(
        {
            "status": "blocked",
            "blockers": [
                {
                    "code": "CAPACITY-SPLIT",
                    "evidence": ["工作包需要 30 个任务，超过单批 max_tasks_per_package 25 的任务数容量预算"],
                    "impact": "无法在单批内交付全部未覆盖任务",
                    "needed": "允许分批并拆分交付边界",
                    "owner": "leader",
                }
            ],
            "tasks": [],
            "depends_on_packages": [],
            "handoffs": [],
        }
    )
    assert (
        planning_v2.validate_package_tasks(
            packages[0],
            capacity_block,
            all_packages=packages,
            spec=SpecDoc.model_validate(SPEC),
            design=DesignDoc.model_validate(DESIGN),
            acceptance_index=[{"index": "AC-001", "requirement_code": "F1"}],
            extra_sources=set(),
        )
        == []
    )


def test_acceptance_command_meta_char_feedback_shows_full_command_and_character() -> None:
    from app.docs.checks import check_task_acceptance
    from app.schemas.docs import TaskCard

    task = TaskCard.model_validate(
        {
            "code": "L1",
            "title": "检查页面文案",
            "parent": "",
            "kind": "impl",
            "module": "M1",
            "sources": ["F1"],
            "description": "实现页面",
            "inputs": [],
            "write_set": ["src/app.py"],
            "outputs": ["src/app.py"],
            "acceptance": [
                {
                    "cmd": ["grep", "-q", "add|edit", "src/app.py"],
                    "pass_criteria": "命中",
                    "from_criterion": "AC-001",
                }
            ],
            "depends_on": [],
            "points": 1,
            "priority": "P0",
            "role": "coder",
        }
    )
    errors = check_task_acceptance(task)
    joined = "\n".join(errors)
    assert "add|edit" in joined
    assert "参数中出现禁用字符 |" in joined


def test_task_input_interface_method_name_error_names_allowed_interface_ids() -> None:
    from app.schemas.docs import DesignDoc, SpecDoc, WorkPackage
    from app.schemas.planning_v2 import PackageTasksOutput
    from tests.integration.test_planning_v2 import DESIGN, SPEC, _task_outputs, _wps

    packages = [WorkPackage.model_validate(item) for item in _wps()]
    output = _task_outputs()["W2"]
    output["tasks"][0]["inputs"] = ["C1.create_todo"]
    errors = planning_v2.validate_package_tasks(
        packages[1],
        PackageTasksOutput.model_validate(output),
        all_packages=packages,
        spec=SpecDoc.model_validate(SPEC),
        design=DesignDoc.model_validate(DESIGN),
        acceptance_index=[{"index": "AC-001", "requirement_code": "F1"}],
        extra_sources=set(),
    )
    joined = "\n".join(errors)
    assert "C1.create_todo" in joined
    assert "只能填写设计接口编号本身" in joined
    assert "当前可用：C1" in joined


@pytest.mark.asyncio
async def test_blocked_output_with_missing_blockers_is_rejected_by_business_validation_then_recovers(tmp_path) -> None:
    responses = _normal_responses()
    invalid = _understanding()
    invalid["status"] = "blocked"
    invalid["blockers"] = []
    responses["planning_v2_understanding"] = [invalid, _understanding()]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("errors")
        calls = _stage_seen(provider, "planning_v2_understanding")
        assert len(calls) == 2
        feedback = "\n".join(calls[1]["material"]["validation_feedback"])
        assert "status=blocked" in feedback and "blockers" in feedback
        stage = state["stages"]["02"]
        assert stage["attempts"] == 2 and stage["retries"] == 1
        assert [row["validation_result"] for row in stage["diagnostics"]] == [
            "validation_failed",
            "passed",
        ]
        assert "blockers" in stage["diagnostics"][0]["issues"][0]["message"]
    finally:
        await client.aclose()


def test_repair_blocked_with_only_fixable_resolutions_is_rejected_and_ready_is_accepted() -> None:
    reviews = {
        "product": {
            "output": {
                "plan_version": 1,
                "verdict": "revise",
                "findings": [
                    {
                        "id": "PR-001",
                        "source": "任务验收",
                        "task_location": "W1-01",
                        "counterexample": "仅显示成功提示但仍未重新读取已保存数据",
                        "impact": "刷新后看不到修改",
                        "minimal_fix": "在测试任务中增加重新读取断言",
                        "recheck": "重跑测试任务",
                    }
                ],
            }
        },
        "technical": {},
    }
    common = {
        "base_version": 1,
        "resolutions": [
            {
                "opinion_id": "PR-001",
                "disposition": "拟修复",
                "rationale": "补充重新读取断言",
                "evidence": "W2-01",
            }
        ],
        "restart_stage": "05",
        "affected_packages": ["W2"],
        "changes": [
            {
                "object_id": "W2-01",
                "original_issue": "缺少重新读取断言",
                "change_requirement": "添加重新读取并断言最新值",
                "must_keep": ["保留其余任务"],
            }
        ],
        "rechecks": [{"opinion_id": "PR-001", "check": "运行 W2-01 验收", "expected": "断言通过"}],
        "blockers": [],
    }
    blocked = planning_v2.RepairOutput.model_validate(
        {
            **common,
            "status": "blocked",
            "blockers": [
                {
                    "code": "B-1",
                    "evidence": ["PR-001"],
                    "impact": "未修复",
                    "needed": "重试",
                    "owner": "leader",
                }
            ],
        }
    )
    errors = planning_v2.validate_repair(
        blocked,
        plan_version=1,
        reviews=reviews,
        package_codes=["W1", "W2", "W3"],
        task_codes=["W1-01", "W2-01", "W3-01"],
        acceptance_index=[{"index": "AC-001"}, {"index": "AC-002"}],
    )
    joined = "\n".join(errors)
    assert "没有任何 需裁决 项" in joined
    assert "必须返回 status=ready" in joined
    ready = planning_v2.RepairOutput.model_validate({**common, "status": "ready"})
    assert (
        planning_v2.validate_repair(
            ready,
            plan_version=1,
            reviews=reviews,
            package_codes=["W1", "W2", "W3"],
            task_codes=["W1-01", "W2-01", "W3-01"],
            acceptance_index=[{"index": "AC-001"}, {"index": "AC-002"}],
        )
        == []
    )


def test_task_paths_reject_colon_function_syntax_and_inside_package_write_conflict() -> None:
    from app.schemas.docs import DesignDoc, SpecDoc, WorkPackage
    from app.schemas.planning_v2 import PackageTasksOutput
    from tests.integration.test_planning_v2 import DESIGN, SPEC, _task_outputs, _wps

    packages = [WorkPackage.model_validate(item) for item in _wps()]
    output = _task_outputs()["W1"]
    output["tasks"][0]["write_set"] = ["src/record.py:save_record"]
    output["tasks"][0]["outputs"] = ["src/record.py:save_record"]
    output["handoffs"][0]["artifact"] = "src/record.py:save_record"
    errors = "\n".join(
        planning_v2.validate_package_tasks(
            packages[0],
            PackageTasksOutput.model_validate(output),
            all_packages=packages,
            spec=SpecDoc.model_validate(SPEC),
            design=DesignDoc.model_validate(DESIGN),
            acceptance_index=[{"index": "AC-001", "requirement_code": "F1"}],
            extra_sources=set(),
        )
    )
    assert "write_set 路径不合法" in errors
    assert "outputs 路径不合法" in errors
    assert "handoff artifact 不合法" in errors

    descriptive = _task_outputs()["W1"]
    descriptive["handoffs"][0]["artifact"] = "C1 interface (list_todos)"
    descriptive_errors = "\n".join(
        planning_v2.validate_package_tasks(
            packages[0],
            PackageTasksOutput.model_validate(descriptive),
            all_packages=packages,
            spec=SpecDoc.model_validate(SPEC),
            design=DesignDoc.model_validate(DESIGN),
            acceptance_index=[{"index": "AC-001", "requirement_code": "F1"}],
            extra_sources=set(),
        )
    )
    assert "handoff artifact 不合法" in descriptive_errors
    assert "当前可用：C1" in descriptive_errors
    mismatch_outputs = _task_outputs()["W1"]
    mismatch_outputs["handoffs"][0]["artifact"] = "src/other.py"
    mismatch_errors = "\n".join(
        planning_v2.validate_package_tasks(
            packages[0],
            PackageTasksOutput.model_validate(mismatch_outputs),
            all_packages=packages,
            spec=SpecDoc.model_validate(SPEC),
            design=DesignDoc.model_validate(DESIGN),
            acceptance_index=[{"index": "AC-001", "requirement_code": "F1"}],
            extra_sources=set(),
        )
    )
    assert "但该任务 outputs 不包含此文件" in mismatch_errors

    duplicate = _task_outputs()["W1"]
    duplicate["tasks"].append(
        {
            **duplicate["tasks"][0],
            "code": "L2",
            "title": "第二个写入者",
            "acceptance": [
                {
                    "cmd": ["node", "--check", "src/record.py"],
                    "pass_criteria": "通过",
                    "from_criterion": "AC-001",
                }
            ],
        }
    )
    overlap_errors = "\n".join(
        planning_v2.validate_package_tasks(
            packages[0],
            PackageTasksOutput.model_validate(duplicate),
            all_packages=packages,
            spec=SpecDoc.model_validate(SPEC),
            design=DesignDoc.model_validate(DESIGN),
            acceptance_index=[{"index": "AC-001", "requirement_code": "F1"}],
            extra_sources=set(),
        )
    )
    assert "都写同一路径" in overlap_errors
    assert "depends_on" in overlap_errors
    assert "tasks[0].write_set" in overlap_errors
    assert "tasks[1].write_set" in overlap_errors


def test_acceptance_cmd_normalizes_pytest_node_ids_and_allows_existing_repo_tests() -> None:
    from app.discussion.models import DecisionPackage, DiscussionBudget, DiscussionSession
    from app.schemas.docs import DesignDoc, SpecDoc
    from app.schemas.planning_v2 import PackagesOutput, PackageTasksOutput
    from tests.integration.test_planning_v2 import (
        DESIGN,
        SPEC,
        _packages,
        _task_outputs,
    )

    spec = SpecDoc.model_validate(SPEC)
    design = DesignDoc.model_validate(DESIGN)
    session = DiscussionSession(
        session_id="S",
        project_id="P",
        leader_bot_id="L",
        participant_bot_ids=["L"],
        status="approved",
        current_round=1,
        budget=DiscussionBudget(),
        requirement_snapshot_hash="h",
        decision_package=DecisionPackage(
            decision_id="D",
            session_id="S",
            requirement_snapshot_hash="h",
            proposal_ids=[],
            dissent_items=[],
            hard_gate_summary={},
            body_md="# req",
            sha256="d",
        ),
    )
    acceptance_index = planning_v2.build_acceptance_index(spec, session)
    packages_output = PackagesOutput.model_validate(_packages())
    raw_outputs = _task_outputs()
    raw_outputs["W2"]["tasks"][0]["acceptance"][0]["cmd"] = [
        "python",
        "-m",
        "pytest",
        "-q",
        "tests/test_record.py::test_save",
    ]
    package_outputs = {key: PackageTasksOutput.model_validate(value) for key, value in raw_outputs.items()}
    _graph, _meta, errors = planning_v2.assemble_plan(
        packages_output=packages_output,
        package_outputs=package_outputs,
        spec=spec,
        design=design,
        acceptance_index=acceptance_index,
        extra_sources=set(),
        capacity_points=600,
        max_points_per_task=8,
        repository_evidence={"authorized": False},
    )
    assert errors == []

    raw_existing = _task_outputs()
    raw_existing["W3"]["tasks"][0]["acceptance"][0]["cmd"] = [
        "python",
        "-m",
        "pytest",
        "-q",
        "tests/test_existing.py::test_old",
    ]
    existing_outputs = {key: PackageTasksOutput.model_validate(value) for key, value in raw_existing.items()}
    evidence = {
        "authorized": True,
        "files": ["tests/test_existing.py"],
        "evidence": [
            {
                "path": "tests/test_existing.py",
                "content": "def test_old():\n    assert True\n",
                "truncated": False,
            }
        ],
    }
    _graph, _meta, existing_errors = planning_v2.assemble_plan(
        packages_output=packages_output,
        package_outputs=existing_outputs,
        spec=spec,
        design=design,
        acceptance_index=acceptance_index,
        extra_sources=set(),
        capacity_points=600,
        max_points_per_task=8,
        repository_evidence=evidence,
    )
    assert existing_errors == []

    raw_existing["W3"]["tasks"][0]["acceptance"][0]["cmd"] = [
        "python",
        "-m",
        "pytest",
        "-q",
        "tests/test_existing.py::test_not_created_yet",
    ]
    future_outputs = {key: PackageTasksOutput.model_validate(value) for key, value in raw_existing.items()}
    _graph, _meta, future_errors = planning_v2.assemble_plan(
        packages_output=packages_output,
        package_outputs=future_outputs,
        spec=spec,
        design=design,
        acceptance_index=acceptance_index,
        extra_sources=set(),
        capacity_points=600,
        max_points_per_task=8,
        repository_evidence=evidence,
    )
    assert any("仓库基线中尚未存在的测试用例" in error for error in future_errors)


def test_task_acceptance_cannot_target_same_package_future_test_file() -> None:
    from app.schemas.docs import DesignDoc, SpecDoc, WorkPackage
    from app.schemas.planning_v2 import PackageTasksOutput
    from tests.integration.test_planning_v2 import DESIGN, SPEC, _task_outputs, _wps

    packages = [WorkPackage.model_validate(item) for item in _wps()]
    output = _task_outputs()["W1"]
    output["tasks"][0]["acceptance"][0]["cmd"] = [
        "node",
        "--test",
        "tests/test_record.js",
    ]
    output["tasks"].append(
        {
            **output["tasks"][0],
            "code": "L2",
            "kind": "test",
            "title": "补充测试文件",
            "write_set": ["tests/test_record.js"],
            "outputs": ["tests/test_record.js"],
            "inputs": ["src/record.py"],
            "depends_on": ["L1"],
            "acceptance": [
                {
                    "cmd": ["node", "--test", "tests/test_record.js"],
                    "pass_criteria": "测试通过",
                    "from_criterion": "AC-001",
                }
            ],
        }
    )
    output["handoffs"] = [
        {
            "artifact": "src/record.py",
            "task_code": "L1",
            "direction": "provide",
            "other_package": "W2",
            "evidence": "W1 L1 产出 src/record.py",
        }
    ]
    errors = "\n".join(
        planning_v2.validate_package_tasks(
            packages[0],
            PackageTasksOutput.model_validate(output),
            all_packages=packages,
            spec=SpecDoc.model_validate(SPEC),
            design=DesignDoc.model_validate(DESIGN),
            acceptance_index=[{"index": "AC-001", "requirement_code": "F1"}],
            extra_sources=set(),
        )
    )
    assert "本包后续或非上游任务产出的文件 tests/test_record.js" in errors
    assert "L2" in errors
    assert "纳入本任务 write_set/outputs" in errors


@pytest.mark.asyncio
async def test_stage05_material_includes_cross_package_handoff_contracts(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, _normal_responses())
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        calls = _stage_seen(provider, "planning_v2_tasks:W1")
        assert calls
        material = calls[0]["material"]
        guide = material["cross_package_handoff_contracts"]
        assert guide
        contract = next(row for row in guide if row["artifact"] == "C1")
        assert contract["provider_packages"] == ["W1"]
        assert contract["consumer_packages"] == ["W3"]
        assert contract["module_packages"] == ["W1", "W2"]
        assert "handoff_artifact_rule" in material
        assert "C1" in material["handoff_artifact_rule"]
        command_rule = material["acceptance_command_rule"]
        assert "shell 元字符" in command_rule["simple_argv_only"]
        assert any("node -e" in item for item in command_rule["forbidden_examples"])
        assert ["python", "-m", "pytest", "-q", "tests/test_record.py"] in command_rule["allowed_examples"]
        assert "任务完成时即可运行" in command_rule["runnable_at_completion"]
        assert "没有固定最低任务数" in material["task_sizing_rule"]
    finally:
        await client.aclose()


def test_program_task_errors_restart_from_stage05_even_when_message_mentions_interface() -> None:
    errors = [
        "W3-01 输入引用不存在: C1（字段 tasks[0].inputs；接口引用只能填写设计接口编号本身；"
        "不能填写 C1.方法名）"
    ]
    assert planning_v2._earliest_restart_stage({}, errors) == "05"


def test_task_global_code_is_rejected_in_package_tasks() -> None:
    from app.schemas.docs import DesignDoc, SpecDoc, WorkPackage
    from app.schemas.planning_v2 import PackageTasksOutput
    from tests.integration.test_planning_v2 import DESIGN, SPEC, _task_outputs, _wps

    packages = [WorkPackage.model_validate(item) for item in _wps()]
    output = _task_outputs()["W1"]
    output["tasks"][0]["code"] = "W1-01"
    errors = "\n".join(
        planning_v2.validate_package_tasks(
            packages[0],
            PackageTasksOutput.model_validate(output),
            all_packages=packages,
            spec=SpecDoc.model_validate(SPEC),
            design=DesignDoc.model_validate(DESIGN),
            acceptance_index=[{"index": "AC-001", "requirement_code": "F1"}],
            extra_sources=set(),
        )
    )
    assert "使用了全局编号格式" in errors
    assert "本地编号" in errors


def test_acceptance_command_inline_interpreter_is_rejected_with_specific_feedback() -> None:
    from app.docs.checks import check_task_acceptance
    from app.schemas.docs import TaskCard

    task = TaskCard.model_validate(
        {
            "code": "L1",
            "title": "检查模块函数",
            "parent": "",
            "kind": "impl",
            "module": "M1",
            "sources": ["F1"],
            "description": "实现模块函数并检查",
            "inputs": [],
            "write_set": ["src/app.py"],
            "outputs": ["src/app.py"],
            "acceptance": [
                {
                    "cmd": ["python", "-c", "import src.app as app; assert callable(app.run)"],
                    "pass_criteria": "函数存在",
                    "from_criterion": "AC-001",
                }
            ],
            "depends_on": [],
            "points": 1,
            "priority": "P0",
            "role": "coder",
        }
    )
    errors = "\n".join(check_task_acceptance(task))
    assert "命令不在执行白名单" in errors
    assert "检测到内联解释器代码" in errors
    assert "python -c" in errors
