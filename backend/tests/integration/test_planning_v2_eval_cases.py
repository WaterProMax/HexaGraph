"""Deterministic checks for the round-2 evaluation scenario catalogue.

These tests never call a model.  They pin the synthetic approved materials and
controlled stage fixtures used by scripts/eval_planning_v2_live.py so a drift
in schemas or validators fails fast before a live run.
"""
from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path

import pytest

from app.discussion import planning as discussion_planning
from app.discussion import planning_v2
from app.discussion.planning_v2_1 import v21_controlled_payloads
from app.schemas.docs import DesignDoc, SpecDoc
from app.schemas.planning_v2 import (
    PackagesOutput,
    PackageTasksOutput,
    ProductReviewOutput,
    StrategyOutput,
    TechnicalReviewOutput,
    UnderstandingOutput,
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

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "planning_v2_eval_cases.py"


def _load_cases():
    spec = importlib.util.spec_from_file_location("planning_v2_eval_cases", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_CASES = _load_cases()


def _first_payload(value):
    # Controlled stage queues hold one response per item; a single dict is also accepted.
    return value[0] if isinstance(value, list) else value


def _acceptance_index(scenario: dict) -> list[dict]:
    rows: list[dict] = []
    seq = 0
    for item in scenario["spec"]["features"]:
        for _ in item.get("acceptance") or []:
            seq += 1
            rows.append(
                {
                    "index": f"AC-{seq:03d}",
                    "requirement_code": item["code"],
                    "requirement_kind": item.get("kind") or "功能",
                    "manual": False,
                }
            )
    return rows


def test_round2_catalogue_contains_all_required_cases() -> None:
    cases = _CASES.scenarios()
    expected = {
        "A01",
        "A02",
        "A03",
        "A04",
        "B01",
        "B02",
        "B03",
        "B04",
        "C01",
        "C02",
        "C03",
        "C04",
        "C05",
        "C05-A",
        "C05-B",
        "C05-C",
        "C05-D",
        "C05-E",
        "C06",
    }
    assert set(cases) == expected
    assert {key for key, case in cases.items() if case["expect"] == "pass"} == {"A01", "A02", "A03", "A04"}
    assert {key for key, case in cases.items() if case["expect"] == "block"} == {"B01", "B02", "B03", "B04"}
    assert {key for key, case in cases.items() if case["expect"] == "escalate"} == {"C05-E", "C06"}
    assert {key for key, case in cases.items() if case["expect"] == "repair"} == {
        "C01", "C02", "C03", "C04", "C05", "C05-A", "C05-B", "C05-C", "C05-D",
    }
    for key, case in cases.items():
        assert case["body_md"].strip(), key
        assert case["goal"].strip(), key
        assert case["key_results"], key
    assert _CASES.legacy_scenarios()["todo"]["name"] == "A01"
    assert _CASES.legacy_scenarios()["interface_conflict"]["name"] == "B02"
    original_w2 = cases["C05"]["controlled"]["tasks:W2"][0]["tasks"][0]
    assert cases["C05"]["title"] == "C05 定向返修范围（仅 W2 缺少验收断言）"
    assert original_w2["description"] == "只验证点击保存后显示成功提示，不检查重新打开读取"
    assert original_w2["acceptance"][0]["pass_criteria"] == "断言页面出现保存成功提示"
    assert "done" not in original_w2
    for name in ("C05-A", "C05-B", "C05-C", "C05-D", "C05-E"):
        variant = cases[name]
        assert variant["variant_of"] == "C05", name
        assert variant["mode"] == "controlled_stage", name
        assert variant["controlled_injection"].strip(), name
        assert variant["live_operations"], name
    c_done = cases["C05-C"]["controlled"]["tasks:W2"][0]["tasks"][0]["done"]
    assert "不检查重新打开读取" in c_done
    assert cases["C05-A"]["controlled"]["tasks:W2"][0]["tasks"][0]["description"] == "编写测试验证保存后重新打开读取真实记录"
    assert "done" not in cases["C05-A"]["controlled"]["tasks:W2"][0]["tasks"][0]
    assert "不检查重新打开读取" in cases["C05-B"]["controlled"]["tasks:W2"][0]["tasks"][0]["description"]
    assert "重新打开" in cases["C05-B"]["controlled"]["tasks:W2"][0]["tasks"][0]["done"]
    assert cases["C05-E"]["expect"] == "escalate"
    assert "08_repair" in cases["C05-E"]["forbid_operations"]


def test_round2_a_and_b_materials_parse_and_b01_is_a_design_gap() -> None:
    cases = _CASES.scenarios()
    for key in ("A01", "A02", "A03", "A04", "B01", "B02", "B03", "B04"):
        case = cases[key]
        spec = SpecDoc.model_validate(case["spec"])
        design = DesignDoc.model_validate(case["design"])
        assert spec.features, key
        assert design.modules, key
        gap = planning_v2.design_gap_errors(spec, design)
        if key == "B01":
            assert gap and gap[0]["code"] == "missing_design_support"
        else:
            assert gap == [], key
    assert cases["A03"]["authorize_repo"] is True
    assert cases["A03"]["repo_files"]
    assert cases["A04"]["expect"] == "pass"


def test_round2_controlled_stage_fixtures_parse_and_trigger_expected_program_checks() -> None:
    cases = _CASES.scenarios()
    expected_assemble_errors = {
        "C03": "W1-01 验收引用了尚未由上游生成的文件: tests/test_record.py",
        "C04": "写入冲突无先后依赖: W1-01 / W2-01 写同一路径 config/app.json",
    }
    for key in ("C01", "C02", "C03", "C04", "C05", "C05-A", "C05-B", "C05-C", "C05-D", "C05-E", "C06"):
        case = cases[key]
        spec = SpecDoc.model_validate(case["spec"])
        design = DesignDoc.model_validate(case["design"])
        controlled = case["controlled"]
        UnderstandingOutput.model_validate(controlled["understanding"])
        StrategyOutput.model_validate(controlled["strategy"])
        packages_output = PackagesOutput.model_validate(controlled["packages"])
        package_outputs = {}
        for code in (package.code for package in packages_output.work_packages):
            payload = _first_payload(controlled[f"tasks:{code}"])
            if isinstance(payload, dict):
                payload = {
                    **payload,
                    "tasks": [
                        {key: value for key, value in task.items() if key != "done"}
                        for task in payload.get("tasks") or []
                    ],
                }
            package_outputs[code] = PackageTasksOutput.model_validate(payload)
        if "product_review" in controlled:
            ProductReviewOutput.model_validate(_first_payload(controlled["product_review"]))
        if "technical_review" in controlled:
            TechnicalReviewOutput.model_validate(_first_payload(controlled["technical_review"]))
        _, _, errors = planning_v2.assemble_plan(
            packages_output=packages_output,
            package_outputs=package_outputs,
            spec=spec,
            design=design,
            acceptance_index=_acceptance_index(case),
            extra_sources=set(),
            capacity_points=600,
            max_points_per_task=8,
        )
        expected = expected_assemble_errors.get(key)
        if expected:
            assert len(errors) == 1 and errors[0].startswith(expected), f"{key}: {errors}"
        else:
            assert errors == [], f"{key}: {errors}"


def _load_eval():
    root = Path(__file__).resolve().parents[3]
    scripts = str(root / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    path = root / "scripts" / "eval_planning_v2_live.py"
    spec = importlib.util.spec_from_file_location("eval_planning_v2_live", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_planning_version_selection_and_failure_classification() -> None:
    eval_script = _load_eval()
    assert eval_script.parse_planning_version("2") == ("2", "2")
    assert eval_script.parse_planning_version("2.1") == ("2", "2.1")
    try:
        eval_script.parse_planning_version("9")
    except ValueError:
        pass
    else:
        raise AssertionError("version 9 was accepted")
    try:
        eval_script.parse_planning_version("2.2")
    except ValueError:
        pass
    else:
        raise AssertionError("version 2.2 was accepted")
    assert eval_script.classify_case(False, "pass", "failed") == "runtime_failure"
    assert eval_script.classify_case(False, "pass", "passed") != "expected_pass"
    assert eval_script.outcome_bucket("runtime_failure") == "技术失败"
    assert eval_script.outcome_bucket("not_executed") == "未执行"
    key, stage, package = eval_script._operation_info("planning_v2_patch:W2", {}, protocol="2.1")
    assert (key, stage, package) == ("patch:W2", "PATCH", "W2")
    records = [
        {"operation_key": "acceptance:W2", "mode": "controlled", "plan_version": 1, "package_code": "W2"},
        {"operation_key": "patch:W2", "mode": "live", "plan_version": 2, "package_code": "W2"},
        {"operation_key": "acceptance:W1", "mode": "controlled", "plan_version": 1, "package_code": "W1"},
        {"operation_key": "acceptance:W3", "mode": "controlled", "plan_version": 1, "package_code": "W3"},
    ]
    versions = [{"plan_version": 1, "repair": {}}, {"plan_version": 2, "repair": {"targeted_packages": ["W2"], "restart_stage": "05"}}]
    checks = {row["name"]: row for row in eval_script._c05_v21_round_checks(versions, records)}
    assert checks["round_1_targeted_packages_only_w2"]["ok"] is True
    assert checks["w1_w3_live_generation_zero_every_round"]["ok"] is True
    assert checks["w2_repaired_by_patch_or_regeneration"]["ok"] is True


def _summarize_live_versions(eval_script, state):
    raw_versions = state.get("versions") if isinstance(state.get("versions"), dict) else {}
    current_key = str(state.get("current_plan_version") or 1)
    versions = []
    for key in sorted(raw_versions, key=lambda value: int(value) if str(value).isdigit() else str(value)):
        version = raw_versions[key]
        if isinstance(version, dict):
            versions.append(eval_script._summarize_version(str(key), version, state, key == current_key))
    if not versions:
        versions = [eval_script._summarize_version(current_key, {}, state, True)]
    return versions


@pytest.mark.asyncio
async def test_pending_requires_exact_coverage_and_zero_dispatch(tmp_path, monkeypatch) -> None:
    eval_script = _load_eval()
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
    observer = eval_script._attach_task_dispatch_observer(run)
    assert observer is not None
    try:
        await discussion_planning.prepare_run(bench, session)
        dispatch_count = observer.poll()
    finally:
        observer.close()

    state = run.artifacts["planning_v2"]
    assert state["status"] == "passed"
    assert state["planning_protocol"] == "2.1"
    assert run.tasks == {}
    assert dispatch_count == 0
    gate = run.gates[-1]
    assert gate["kind"] == "PLAN基线确认"
    assert gate["status"] == "pending"
    state_summary = (gate.get("payload") or {}).get("planning_v2") or {}
    gate_validation = {"ok": True, "context_ok": True, "error": "", "context_error": ""}
    gate_info = eval_script._gate_info(run, {"status": "passed", "gate": gate}, gate_validation)
    scenario = _CASES.scenarios()["A01"]
    acceptance = state["acceptance_index"]
    versions = _summarize_live_versions(eval_script, state)
    current = versions[-1]
    provider_records = getattr(provider, "records", [])

    def case_checks(observations, *, versions_override=None, gate_info_override=None):
        check_versions = versions_override if versions_override is not None else versions
        check_gate = gate_info_override if gate_info_override is not None else gate_info
        rows = eval_script._case_checks(
            scenario,
            state,
            check_versions,
            check_gate,
            provider_records,
            provider,
            state_summary,
            planning_protocol="2.1",
            observations=observations,
        )
        return {row["name"]: row for row in rows}, rows

    good = eval_script._planning_observations(run, current, acceptance, dispatch_count)
    assert good["coverage_ids_exact"] is True
    assert good["materialized_count"] == good["dispatch_count"] == 0
    good_map, good_rows = case_checks(good)
    assert all(row["ok"] for row in good_rows), [row for row in good_rows if not row["ok"]]
    assert good_map["plan_gate_pending"]["ok"] is True

    summary_without_ids = copy.deepcopy(current)
    for row in summary_without_ids["reviews"]["product"]["coverage"]:
        row.pop("acceptance_index", None)
    recovered = eval_script._planning_observations(run, summary_without_ids, acceptance, 0)
    assert recovered["coverage_ids_exact"] is True

    duplicate_current = copy.deepcopy(current)
    product_coverage = duplicate_current["reviews"]["product"]["coverage"]
    assert len(product_coverage) == len(acceptance) >= 2
    assert all(row.get("acceptance_index") for row in product_coverage)
    product_coverage[-1]["acceptance_index"] = product_coverage[0]["acceptance_index"]
    duplicate = eval_script._planning_observations(run, duplicate_current, acceptance, 0)
    assert duplicate["coverage_ids_exact"] is False
    duplicate_map, duplicate_rows = case_checks(duplicate, versions_override=[duplicate_current])
    assert not all(row["ok"] for row in duplicate_rows)
    assert duplicate_map["coverage_ids_exact"]["ok"] is False
    assert duplicate_map["all_acceptance_covered_complete"]["ok"] is True

    doc_failure_gate = copy.deepcopy(gate)
    doc_failure_gate["kind"] = "文档检查失败"
    doc_failure_gate["status"] = "pending"
    doc_failure_info = eval_script._gate_info(
        run,
        {"status": "blocked", "gate": doc_failure_gate},
        gate_validation,
    )
    assert doc_failure_info["plan_gate_pending"] is False
    doc_failure_map, doc_failure_rows = case_checks(good, gate_info_override=doc_failure_info)
    assert not all(row["ok"] for row in doc_failure_rows)
    assert doc_failure_map["plan_gate_pending"]["ok"] is False

    stale_current = copy.deepcopy(current)
    for role in ("product", "technical"):
        stale_current["reviews"][role]["plan_version"] = 0
        stale_current["reviews"][role]["output_plan_version"] = 0
    stale_map, stale_rows = case_checks(good, versions_override=[stale_current])
    assert not all(row["ok"] for row in stale_rows)
    assert stale_map["reviews_match_current_version"]["ok"] is False

    materialized_run = copy.copy(run)
    materialized_run.tasks = {"W1-01": {"code": "W1-01"}}
    materialized = eval_script._planning_observations(materialized_run, current, acceptance, 0)
    assert materialized["materialized_count"] == 1
    materialized_map, materialized_rows = case_checks(materialized)
    assert not all(row["ok"] for row in materialized_rows)
    assert materialized_map["no_materialized_tasks"]["ok"] is False
    assert run.tasks == {}

    events_before = list(run.events)
    dispatch_observer = eval_script._attach_task_dispatch_observer(run)
    assert dispatch_observer is not None
    try:
        run.tasks["W1-01"] = {"code": "W1-01"}
        bench.emit(
            run,
            "task.state_changed",
            "W1-01",
            {"code": "W1-01", "from": "pending", "to": "running", "event": "start"},
            actor="system",
        )
        run.tasks.clear()
        dispatched = dispatch_observer.poll()
    finally:
        dispatch_observer.close()
        run.tasks.clear()
        run.events[:] = events_before
    assert dispatched == 1
    dispatched_obs = eval_script._planning_observations(run, current, acceptance, dispatched)
    assert dispatched_obs["materialized_count"] == 0
    assert dispatched_obs["dispatch_count"] == 1
    dispatched_map, dispatched_rows = case_checks(dispatched_obs)
    assert not all(row["ok"] for row in dispatched_rows)
    assert dispatched_map["no_dispatched_tasks"]["ok"] is False

    unobserved = eval_script._planning_observations(run, current, acceptance, None)
    assert unobserved["dispatch_count"] is None
    unobserved_map, unobserved_rows = case_checks(unobserved)
    assert not all(row["ok"] for row in unobserved_rows)
    assert unobserved_map["no_dispatched_tasks"]["ok"] is False

    def fail_subscribe(*_args, **_kwargs):
        raise RuntimeError("event bus unavailable")

    monkeypatch.setattr(eval_script.BUS, "subscribe", fail_subscribe)
    assert eval_script._attach_task_dispatch_observer(run) is None
