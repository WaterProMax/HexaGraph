"""Deterministic checks for the round-2 evaluation scenario catalogue.

These tests never call a model.  They pin the synthetic approved materials and
controlled stage fixtures used by scripts/eval_planning_v2_live.py so a drift
in schemas or validators fails fast before a live run.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from app.discussion import planning_v2
from app.schemas.docs import DesignDoc, SpecDoc
from app.schemas.planning_v2 import (
    PackagesOutput,
    PackageTasksOutput,
    ProductReviewOutput,
    StrategyOutput,
    TechnicalReviewOutput,
    UnderstandingOutput,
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
