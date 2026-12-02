from __future__ import annotations

import copy
import json

import pytest
from pydantic import ValidationError

from app.agents.design_output import normalize_design_output
from app.agents.runtime import RoleRegistry, call_agent
from app.docs.checks import check_design
from app.errors import AgentOutputError
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.docs import DesignDoc, SpecDoc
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
async def test_design_format_retry_switches_to_configured_alternate_slot() -> None:
    bad = _model_output()
    bad["interfaces"][0]["inputs"] = "amount: {type: integer}"
    provider = ScriptedProvider([bad, _model_output()])
    result = await call_agent(
        "architect", {"spec": {}}, registry=RoleRegistry(load_roles()), gateway=Gateway(load_models(), provider)
    )
    assert isinstance(result, DesignDoc)
    assert [call["slot"] for call in provider.calls] == ["flagship", "flagship_alt"]
