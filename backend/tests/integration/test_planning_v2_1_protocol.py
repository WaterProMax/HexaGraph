"""Planning V2.1 prompt bundle, resume keys, and explicit protocol selection."""

from __future__ import annotations

import pytest

from app.discussion import planning as discussion_planning
from app.discussion import planning_v2 as v2
from app.discussion.planning_v2_1 import (
    PROTOCOL_NOTE,
    capture_freeze,
    commit_substage,
    load_prompt_bundle_v21,
    refuse_protocol_upgrade,
    resume_key,
    stage_user_payload,
    v21_controlled_payloads,
)
from tests.integration.test_planning_v2 import (
    DESIGN,
    _app,
    _packages,
    _product_review,
    _seed_planning_v2,
    _strategy,
    _task_outputs,
    _technical_review,
    _understanding,
)


def test_bundle_and_resume() -> None:
    old = v2.load_prompt_bundle()
    new = load_prompt_bundle_v21()
    assert set(old.versions) == {"01", "02", "03", "04", "05", "06", "07", "08"}
    assert set(new.versions) == {
        "01", "02", "03", "04A", "04B", "05A", "05B", "05C", "06", "07", "08", "PATCH",
    }
    for code in ("01", "02", "03", "06", "07"):
        assert old.versions[code]["sha256"] == new.versions[code]["sha256"]
    assert old.versions["08"]["sha256"] != new.versions["08"]["sha256"]
    system = new.system_for("ROLE", "04A")
    assert "先分清谁对结果负责" in system
    assert PROTOCOL_NOTE in system
    assert "确定跨包交付清单" not in system
    assert "把需求清单和技术策略转化为" not in system
    schema = stage_user_payload("04A", {"goal": "保存记录"})["schema"]
    assert "artifact_id" not in schema
    intent_schema = stage_user_payload("05A", {"package": "W1"})["schema"]
    assert "points" not in intent_schema
    repair_schema = stage_user_payload("08", {"findings": []})["schema"]
    assert "restart_stage" not in repair_schema
    assert "affected_packages" not in repair_schema
    base_kwargs = {
        "session_id": "s",
        "protocol": "2.1",
        "substage": "05C",
        "package": "W2",
        "object_id": "W2-01",
        "input_digest": "abc",
    }
    base = resume_key(**base_kwargs)
    variants = [
        {"session_id": "other"},
        {"protocol": "2"},
        {"substage": "05B"},
        {"package": "W1"},
        {"object_id": "W2-02"},
        {"input_digest": "def"},
    ]
    keys = {resume_key(**{**base_kwargs, **change}) for change in variants}
    assert base not in keys
    assert len(keys) == len(variants)


def test_stale_substage_result_is_not_written() -> None:
    state = {
        "planning_protocol": "2.1",
        "manifest_digest": "digest-1",
        "current_plan_version": 1,
        "repository_analysis_authorized": False,
        "repository_evidence_version": "",
        "stages": {},
        "packages": {},
    }
    frozen = capture_freeze(state)
    result = {"status": "completed", "output": {"status": "ready"}, "input_digest": "abc"}
    state["manifest_digest"] = "digest-2"
    assert commit_substage(state, "04A", result, frozen) is False
    assert state["stages"] == {}
    state["manifest_digest"] = "digest-1"
    state["current_plan_version"] = 2
    assert commit_substage(state, "04A", result, frozen) is False
    state["current_plan_version"] = 1
    assert commit_substage(state, "04A", result, frozen, repository_evidence={"authorized": True}) is False
    assert commit_substage(state, "04A", result, frozen) is True
    assert state["stages"]["04A"]["status"] == "completed"
    legacy = {"planning_version": 2, "manifest_digest": "old", "stages": {"04": {"status": "completed"}}}
    refused = refuse_protocol_upgrade(legacy, "2.1")
    assert refused and "旧结果写入新协议" in refused
    assert legacy["stages"]["04"]["status"] == "completed"


def test_manifest_keeps_v2_bytes_until_protocol_is_explicit(monkeypatch) -> None:
    class _Record:
        session_id = "s"
        project_id = "p"
        leader_bot_id = "leader"
        planning_version = 2
        planning_protocol = ""

    class _Run:
        artifacts = {"planning_version": 2}
        limits = {"plan": {}}

    assert v2.effective_planning_protocol(_Record(), _Run()) == "2"
    _Record.planning_protocol = "2.1"
    _Run.artifacts = {"planning_version": 2, "planning_protocol": "2.1"}
    assert v2.effective_planning_protocol(_Record(), _Run()) == "2.1"
    _Run.artifacts = {"planning_version": 2, "planning_protocol": "2"}
    with pytest.raises(v2.ValidationFailed, match="规划协议"):
        v2.effective_planning_protocol(_Record(), _Run())


@pytest.mark.asyncio
async def test_explicit_v21_reaches_pending_plan_without_tasks(tmp_path) -> None:
    adapted = v21_controlled_payloads(
        {
            "understanding": _understanding(),
            "strategy": _strategy(),
            "packages": _packages(),
            "tasks": _task_outputs(),
            "product_review": _product_review(),
            "technical_review": _technical_review(),
        },
        design=DESIGN,
    )
    responses = {
        "planning_v2_understanding": [adapted["understanding"]],
        "planning_v2_strategy": [adapted["strategy"]],
        "planning_v2_packages": [adapted["packages"]],
        "planning_v2_artifacts": [adapted["artifacts"]],
        "planning_v2_06_product": [adapted["product_review"]],
        "planning_v2_07_technical": [adapted["technical_review"]],
    }
    for code in ("W1", "W2", "W3"):
        responses[f"planning_v2_intents:{code}"] = [adapted[f"intents:{code}"]]
        responses[f"planning_v2_bindings:{code}"] = [adapted[f"bindings:{code}"]]
        responses[f"planning_v2_acceptance:{code}"] = [adapted[f"acceptance:{code}"]]
    app, bench, provider = _app(tmp_path, responses)
    _client, session, run = await _seed_planning_v2(app, bench)
    await discussion_planning.set_planning_protocol(bench, session, "2.1")
    await discussion_planning.prepare_run(bench, session)
    state = run.artifacts["planning_v2"]
    assert state["status"] == "passed", {
        "message": state.get("message"),
        "errors": state.get("errors"),
        "stage_status": {
            key: value.get("status") if isinstance(value, dict) else value
            for key, value in (state.get("stages") or {}).items()
        },
        "stage_errors": {
            key: value.get("errors")
            for key, value in (state.get("stages") or {}).items()
            if isinstance(value, dict) and value.get("errors")
        },
    }
    assert state["planning_protocol"] == "2.1"
    manifest_prompts = (state.get("manifest") or {}).get("prompt_versions") or {}
    assert set(manifest_prompts) >= {"04A", "04B", "05A", "05B", "05C", "PATCH"}
    assert "04" not in manifest_prompts
    package_call = next(item for item in provider.seen if "先分清谁对结果负责" in item["system"])
    assert PROTOCOL_NOTE in package_call["system"]
    assert "确定跨包交付清单" not in package_call["system"]
    assert run.tasks == {}
    gate = run.gates[-1]
    assert gate["kind"] == "PLAN基线确认"
    assert gate["status"] == "pending"
    assert gate["payload"]["planning_version"] == 2
    assert gate["payload"]["planning_protocol"] == "2.1"
    tasks = state["versions"]["1"]["task_graph"]["tasks"]
    codes = {task["code"] for task in tasks}
    assert codes == {"W1-01", "W2-01", "W3-01"}
    assert all("ART-" not in str(task) for task in tasks)
    by_code = {task["code"]: task for task in tasks}
    assert "W1-01" in by_code["W2-01"]["depends_on"]
    assert "W1-01" not in by_code["W3-01"]["depends_on"]
