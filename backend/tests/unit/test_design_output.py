from __future__ import annotations

import copy
import json

import pytest
from pydantic import ValidationError

from app.agents.design_output import (
    normalize_design_output,
    normalize_review_output,
    normalize_spec_output,
    normalize_task_output,
)
from app.agents.runtime import RoleRegistry, call_agent
from app.docs.checks import check_design
from app.errors import AgentOutputError
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import CodeReview
from app.schemas.design_input import DesignIntake, SpecIntake
from app.schemas.docs import DesignDoc, SpecDoc, TaskGraph
from app.settings import load_models, load_roles


def _model_output() -> dict:
    return {
        "modules": [
            {"code": "M1", "name": "记账", "responsibility": "保存账目", "sources": "F-01, F-02", "provides": "C1", "depends_on": "", "data": "D1"},
            {"code": "M2", "name": "页面", "responsibility": "呈现账目", "sources": "F-01，F-02", "provides": "", "depends_on": "M1", "data": ""},
        ],
        "interfaces": [{"code": "C1", "provider": "M1", "consumers": "M2", "inputs": "", "outputs": "", "errors": ""}],
        "data": "", "decisions": "", "contingencies": "",
    }


def test_model_id_lists_convert_without_mutating_input_or_dropping_references() -> None:
    raw = _model_output()
    before = copy.deepcopy(raw)
    doc = DesignDoc.model_validate(normalize_design_output(raw))
    assert raw == before
    assert doc.modules[0].sources == ["F-01", "F-02"]
    assert doc.modules[1].sources == ["F-01", "F-02"]
    assert doc.modules[0].data == ["D1"]
    assert doc.modules[1].depends_on == ["M1"]
    assert doc.interfaces[0].consumers == ["M2"]
    assert doc.interfaces[0].inputs == doc.interfaces[0].outputs == []
    assert normalize_design_output(doc.model_dump()) == doc.model_dump()


@pytest.mark.parametrize("field,value", [("sources", "用户想要记账, 可能需要云同步"), ("sources", "F-01,,F-02"), ("depends_on", True)])
def test_ambiguous_values_still_fail_schema(field, value) -> None:
    raw = _model_output()
    raw["modules"][0][field] = value
    with pytest.raises(ValidationError):
        DesignDoc.model_validate(normalize_design_output(raw))


def test_interface_field_prose_is_not_discarded_or_fabricated() -> None:
    raw = _model_output()
    raw["interfaces"][0]["inputs"] = "amount: number, category: string"
    with pytest.raises(ValidationError):
        DesignDoc.model_validate(normalize_design_output(raw))


def test_interface_field_names_and_error_codes_are_preserved() -> None:
    raw = _model_output()
    raw["interfaces"][0].update(
        inputs="amount, category, date, note, type",
        outputs="success, error",
        errors="invalid_amount, invalid_category",
    )
    before = copy.deepcopy(raw)
    doc = DesignDoc.model_validate(normalize_design_output(raw))
    interface = doc.interfaces[0]
    assert [field.name for field in interface.inputs] == ["amount", "category", "date", "note", "type"]
    assert [field.name for field in interface.outputs] == ["success", "error"]
    assert interface.errors == ["invalid_amount", "invalid_category"]
    assert raw == before
    assert normalize_design_output(doc.model_dump()) == doc.model_dump()


def test_interface_mixed_field_list_retains_explicit_types() -> None:
    raw = _model_output()
    raw["interfaces"][0]["inputs"] = ["category", {"name": "amount", "type": "integer", "required": False}]
    doc = DesignDoc.model_validate(normalize_design_output(raw))
    assert doc.interfaces[0].inputs[0].name == "category"
    assert doc.interfaces[0].inputs[1].type == "integer"
    assert doc.interfaces[0].inputs[1].required is False


@pytest.mark.parametrize("extra_escaped", [False, True])
def test_stringified_json_arrays_preserve_all_field_metadata(extra_escaped) -> None:
    raw = _model_output()
    fields = [{"name": "amount", "type": "integer", "description": "以分计", "required": False}]
    encoded = json.dumps(fields, ensure_ascii=False)
    raw["interfaces"][0]["inputs"] = encoded.replace('"', '\\"') if extra_escaped else encoded
    raw["interfaces"][0]["outputs"] = '[{"name":"success","type":"boolean"}]'
    raw["interfaces"][0]["errors"] = '["invalid_amount"]'
    doc = DesignDoc.model_validate(normalize_design_output(raw))
    assert [field.model_dump() for field in doc.interfaces[0].inputs] == fields
    assert doc.interfaces[0].outputs[0].type == "boolean"
    assert doc.interfaces[0].errors == ["invalid_amount"]


@pytest.mark.parametrize("value", ["amount,,category", "amount (金额)", "amount: integer", "amount, 删除旧数据"])
def test_ambiguous_interface_content_is_not_reinterpreted(value) -> None:
    raw = _model_output()
    raw["interfaces"][0]["inputs"] = value
    with pytest.raises(ValidationError):
        DesignDoc.model_validate(normalize_design_output(raw))


def test_flattened_key_value_lines_become_one_record() -> None:
    raw = {
        "chapters": ["概述", "模块", "接口", "数据", "决策", "预案", "附录"],
        "modules": [
            "code: M1",
            "name: 温度转换",
            "responsibility: 实现摄氏温度到华氏温度的转换功能。",
            'sources: ["F1"]',
            'provides: ["C1"]',
            "depends_on: []",
            "data: []",
        ],
        "interfaces": [
            "code: C1",
            "provider: M1",
            "consumers: []",
            'inputs: [{"name": "celsius", "type": "float", "required": true, "description": "摄氏温度值"}]',
            'outputs: [{"name": "fahrenheit", "type": "float", "required": true, "description": "华氏温度值"}]',
            "errors: []",
        ],
        "data": [],
        "decisions": [
            "code: D1",
            "decision: 函数实现放在 src/convert.py。",
            "reason: 原文明确要求。",
        ],
        "contingencies": [],
    }
    before = copy.deepcopy(raw)
    doc = DesignDoc.model_validate(normalize_design_output(raw))
    assert raw == before
    assert doc.modules[0].code == "M1"
    assert doc.modules[0].sources == ["F1"]
    assert doc.modules[0].depends_on == []
    assert doc.interfaces[0].inputs[0].name == "celsius"
    assert doc.interfaces[0].inputs[0].type == "float"
    assert doc.decisions[0]["code"] == "D1"
    assert normalize_design_output(doc.model_dump()) == doc.model_dump()


def test_spec_keeps_embedded_record_and_decodes_object_strings() -> None:
    raw = {
        "chapters": ["用户与场景", "功能", "非功能需求", "还没定的问题", "附录"],
        "scenarios": ["S1: 开发者在测试中调用换算函数。"],
        "features": [
            "F1: 摄氏转华氏",
            'F1: {"code":"F1","kind":"功能","title":"摄氏转华氏","scenario":"S1","priority":"P0","impact":"核心换算","acceptance":["0 得到 32.0"],"sources":["功能"]}',
        ],
        "nonfunc": [],
        "out_of_scope": ['{"code":"N1","title":"命令行工具"}'],
        "open_questions": [],
    }
    before = copy.deepcopy(raw)
    spec = SpecIntake.model_validate({"spec": normalize_spec_output(raw), "missing": [], "notes": ""}).spec
    assert raw == before
    assert spec.scenarios == [{"code": "S1", "title": "开发者在测试中调用换算函数。"}]
    assert spec.features[0].acceptance == ["0 得到 32.0"]
    assert spec.out_of_scope == [{"code": "N1", "title": "命令行工具"}]
    assert len(spec.features) == 1


def test_review_ok_flag_maps_to_pass_fail() -> None:
    passed = CodeReview.model_validate(normalize_review_output({"ok": True, "verdict": "pytest 已通过"}))
    failed = CodeReview.model_validate(normalize_review_output({"ok": False}))
    kept = CodeReview.model_validate(normalize_review_output({"ok": False, "verdict": "pass", "issues": []}))
    assert passed.verdict == "pass"
    assert failed.verdict == "fail"
    assert kept.verdict == "pass"


def test_null_task_lists_become_empty_and_budget_uses_default() -> None:
    raw = {
        "tasks": [{
            "code": "T1",
            "title": "脚手架",
            "kind": "scaffold",
            "module": "M1",
            "sources": None,
            "description": "创建文件",
            "inputs": None,
            "write_set": None,
            "outputs": None,
            "acceptance": None,
            "depends_on": None,
            "points": 2,
            "priority": "P0",
            "role": "coder",
            "budget": None,
        }],
        "capacity": 40,
        "notes": "",
    }
    before = copy.deepcopy(raw)
    graph = TaskGraph.model_validate(normalize_task_output(raw))
    assert raw["tasks"][0]["sources"] is None
    assert before["tasks"][0]["budget"] is None
    task = graph.tasks[0]
    assert task.sources == task.write_set == task.acceptance == []
    assert task.budget.max_tool_steps == 30


def test_spec_title_line_without_a_record_still_fails() -> None:
    raw = {"features": ["F1: 摄氏转华氏"], "scenarios": [], "nonfunc": [], "out_of_scope": []}
    with pytest.raises(ValidationError):
        SpecDoc.model_validate(normalize_spec_output(raw))


@pytest.mark.asyncio
async def test_spec_writer_receives_schema_and_unwraps_complete_document() -> None:
    doc = {"features": [{
        "code": "F1", "kind": "功能", "title": "记录", "priority": "P0", "scenario": "S1",
        "impact": "核心", "acceptance": ["保存成功"], "sources": ["初步做法"],
    }], "scenarios": [{"code": "S1"}]}
    wrapped = {"ok": True, "spec_doc": doc}
    before = copy.deepcopy(wrapped)
    provider = ScriptedProvider([wrapped])
    result = await call_agent(
        "spec_writer", {"baseline": doc}, registry=RoleRegistry(load_roles()), gateway=Gateway(load_models(), provider),
    )
    assert wrapped == before
    assert result.features[0].priority == "P0"
    assert len(provider.calls) == 1
    assert '"$defs"' in provider.calls[0]["messages"][0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{"ok": True}, {"ok": True, "spec_doc": {"features": ["F-01"]}}])
async def test_spec_acknowledgement_and_feature_ids_are_not_accepted_as_empty_spec(bad) -> None:
    provider = ScriptedProvider([bad, bad])
    with pytest.raises(AgentOutputError) as caught:
        await call_agent(
            "spec_writer", {}, registry=RoleRegistry(load_roles()), gateway=Gateway(load_models(), provider),
        )
    assert caught.value.category == "invalid_structure"
    assert "features" in caught.value.validation_details
    assert "完整对象" in provider.calls[1]["messages"][-1]["content"]


def test_prose_string_list_is_not_rebuilt() -> None:
    raw = _model_output()
    raw["modules"] = ["温度转换模块负责换算"]
    with pytest.raises(ValidationError):
        DesignDoc.model_validate(normalize_design_output(raw))


def test_normalization_does_not_bypass_dependency_checks() -> None:
    raw = _model_output()
    raw["modules"][0]["depends_on"] = "M404"
    doc = DesignDoc.model_validate(normalize_design_output(raw))
    assert "M1 依赖不存在: M404" in check_design(doc, SpecDoc(), [])


@pytest.mark.asyncio
async def test_architect_uses_schema_and_normalizes_before_paid_retry() -> None:
    provider = ScriptedProvider([_model_output()])
    doc = await call_agent(
        "architect", {"spec": {}}, registry=RoleRegistry(load_roles()), gateway=Gateway(load_models(), provider)
    )
    assert isinstance(doc, DesignDoc)
    assert len(provider.calls) == 1
    assert '"$defs"' in provider.calls[0]["messages"][0]["content"]
    assert doc.modules[0].sources == ["F-01", "F-02"]


@pytest.mark.asyncio
async def test_unrepairable_design_reports_paths_without_model_values() -> None:
    raw = _model_output()
    raw["modules"][0]["sources"] = "PRIVATE-MODEL-OUTPUT"
    provider = ScriptedProvider([raw, raw])
    with pytest.raises(AgentOutputError) as caught:
        await call_agent(
            "architect", {"spec": {}}, registry=RoleRegistry(load_roles()), gateway=Gateway(load_models(), provider)
        )
    assert "modules.0.sources (list_type)" in caught.value.validation_details
    assert "PRIVATE-MODEL-OUTPUT" not in caught.value.validation_details
    assert "PRIVATE-MODEL-OUTPUT" not in provider.calls[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_design_importer_repairs_flattened_records_before_retry() -> None:
    design = {
        "chapters": ["概述", "模块", "接口", "数据", "决策", "预案", "附录"],
        "modules": ["code: M1", "name: 温度转换", "responsibility: 换算", 'sources: ["F1"]', "provides: []", "depends_on: []", "data: []"],
        "interfaces": [],
        "data": [],
        "decisions": [],
        "contingencies": [],
    }
    provider = ScriptedProvider([{"design": design, "missing": [], "notes": "", "section_map": []}])
    result = await call_agent(
        "design_importer",
        {"design_input": {}, "spec": {}},
        registry=RoleRegistry(load_roles()),
        gateway=Gateway(load_models(), provider),
    )
    assert isinstance(result, DesignIntake)
    assert len(provider.calls) == 1
    assert result.design.modules[0].sources == ["F1"]


@pytest.mark.asyncio
async def test_design_format_retry_stays_on_design_author() -> None:
    bad = _model_output()
    bad["interfaces"][0]["inputs"] = "amount: {type: integer}"
    provider = ScriptedProvider([bad, _model_output()])
    result = await call_agent(
        "architect", {"spec": {}}, registry=RoleRegistry(load_roles()), gateway=Gateway(load_models(), provider)
    )
    assert isinstance(result, DesignDoc)
    assert [call["slot"] for call in provider.calls] == ["design_author", "design_author"]
