import copy
import json

import pytest

from app.discussion import planning_v2_1 as planner
from tests.integration import test_planning_v2_1_protocol as protocol


POLICY = dict(available_host_commands=["python", "node"],
              allowed_command_prefixes=["python -m pytest", "node"], forbidden_command_prefixes=[])
TEST = "tests/test_store.py"
COMMAND = ["python", "-m", "pytest", "-q", TEST]
ROWS = [dict(task_code="L1", write_set=["src/store.py"], outputs=["src/store.py"]),
        dict(task_code="L2", depends_on=["L1"], write_set=[TEST], outputs=[TEST])]


def test_commands_follow_completion_files():
    for code, expected in (("L1", []), ("L2", [COMMAND])):
        files = planner.files_available_at_completion(code, ROWS)
        assert planner.command_candidates(sorted(files), POLICY) == expected
    assert planner.command_candidates(["a.test.mjs", "a.test.mjs"], POLICY) == [["node", "--test", "a.test.mjs"]]


def test_denied_or_empty_command():
    assert not planner.command_candidates([TEST], dict(POLICY, forbidden_command_prefixes=["pytest"]))
    assert not planner.command_candidates([TEST], dict(POLICY, available_host_commands=[]))
    assert not planner.command_candidates(["-x.test.js", "../test_x.py", "test_a;echo.py", "node -e"], POLICY)
    smoke = "tests/test_smoke.py"
    assert not planner.command_candidates([smoke], dict(POLICY, placeholder_files=[smoke]))
    assert planner.command_candidates([smoke], POLICY)


def test_05b_rejects_impossible_check_before_05c():
    from types import SimpleNamespace
    from app.schemas.planning_v2_1 import BindingsOutputV21

    assigned = [dict(local_code="L1", acceptance_indexes=["AC-001"]), dict(local_code="L2")]
    ac = [dict(index="AC-001", text="保存后重开读取", manual=False)]
    policy = dict(POLICY, allowed_command_prefixes=[" ".join(COMMAND)])
    output = BindingsOutputV21(status="ready", bindings=ROWS)
    errors = planner._validate_bindings(
        output, package_code="W1", assigned=assigned, registry={"artifacts": []},
        packages_output=SimpleNamespace(assignments=[]), limits={}, acceptance_index=ac,
        baseline_files=set(), context=policy)
    assert all(s in str(errors) for s in ("L1", "AC-001", TEST, "不可用"))
    for context in (POLICY, dict(policy, allowed_command_prefixes=["node verify.js"]), {}):
        assert not planner.acceptance_feasibility_errors(assigned, ROWS, ac, set(), context)
    assert not planner.acceptance_feasibility_errors(assigned, ROWS, [dict(ac[0], manual=True)], set(), policy)
    assert not planner.acceptance_feasibility_errors(assigned, ROWS, ac, {TEST}, policy)
    assert not planner.acceptance_feasibility_errors(assigned, [dict(ROWS[0], write_set=[TEST])], ac, set(), policy)
    assert not planner.acceptance_feasibility_errors([dict(assigned[0], local_code="L3")],
        ROWS + [dict(task_code="L3", depends_on=["L2"])], ac, set(), policy)


def test_check_feedback_preserves_siblings():
    sibling = {"status": "completed"}
    state = {"packages": {"W1": {"substages": {"05A": {}, "05B": {}, "05C": {}}}, "W2": sibling}}
    result = dict(package="W1", source_stage="05C", upstream_issue={"stage": "05B", "object_id": "L1"})
    assert not planner._route_upstream(state, result, {"validation_retries": 1})["stop"]
    assert state["packages"]["W2"] is sibling
    assert list(state["packages"]["W1"]["substages"]) == ["05A"]
    assert planner._route_upstream(state, result, {"validation_retries": 1})["stop"]


@pytest.mark.asyncio
async def test_missing_runner_returns_local_bindings_with_original_context(tmp_path, monkeypatch):
    from copy import deepcopy

    adapted = planner.v21_controlled_payloads(dict(
        understanding=protocol._understanding(), strategy=protocol._strategy(), packages=protocol._packages(),
        tasks=protocol._task_outputs(), product_review=protocol._product_review(),
        technical_review=protocol._technical_review()), design=protocol.DESIGN)
    responses = {f"planning_v2_{key}": [value] for key, value in adapted.items()}
    responses["planning_v2_06_product"] = [adapted["product_review"]]
    responses["planning_v2_07_technical"] = [adapted["technical_review"]]
    first = adapted["bindings:W1"]
    corrected = deepcopy(first)
    for field in ("write_set", "outputs"):
        corrected["bindings"][0][field].append(TEST)
    responses["planning_v2_bindings:W1"].append(corrected)
    issue = dict(stage="05B", object_id="L1", missing="缺少独立重读测试入口", impact="无法校验保存后重读")
    checks = deepcopy(adapted["acceptance:W1"])
    checks["checks"][0]["acceptance"][0]["cmd"] = COMMAND
    responses["planning_v2_acceptance:W1"] = [{"upstream_issue": issue}, checks]
    stages = []
    call = planner.v2._call_stage

    async def observe(**kwargs):
        if kwargs["stage_code"] in {"05A", "05B", "05C"}:
            stages.append((kwargs["stage_code"], deepcopy(kwargs["material"])))
        return await call(**kwargs)

    monkeypatch.setattr(planner.v2, "_call_stage", observe)
    app, bench, _ = protocol._app(tmp_path, responses)
    _, session, run = await protocol._seed_planning_v2(app, bench)
    await protocol.discussion_planning.set_planning_protocol(bench, session, "2.1")
    await protocol.discussion_planning.prepare_run(bench, session)
    local = [(stage, m) for stage, m in stages if m["package_code"] == "W1"]
    assert [stage for stage, _ in local] == ["05A", "05B", "05C", "05B", "05C"]
    assert len(stages) == 11
    assert local[2][1]["command_candidates_by_task"]["L1"] == []
    assert COMMAND in local[4][1]["command_candidates_by_task"]["L1"]
    assert TEST not in local[2][1]["planned_files_by_task"]["L1"]
    assert TEST in local[4][1]["planned_files_by_task"]["L1"]
    assert TEST not in local[4][1]["baseline_files"]
    assert run.gates[-1]["kind"] == "PLAN基线确认", run.artifacts["planning_v2"].get("errors")
    assert not run.tasks
    feedback = local[3][1]["upstream_feedback"]
    assert feedback["missing"] == issue["missing"]
    assert feedback["previous_bindings"] == first["bindings"]
    assert "AC-001" in local[1][1]["automatic_indexes_by_task"]["L1"]
    assert "test_*.py" in local[1][1]["test_file_patterns"]


def test_patterns_respect_host_and_denials():
    assert planner.test_file_patterns(dict(POLICY, available_host_commands=[])) == []
    assert planner.test_file_patterns(dict(POLICY, forbidden_command_prefixes=["pytest", "node --test"])) == []
    assert planner.test_file_patterns(dict(POLICY, available_host_commands=["node"])) == [
        "*.test.js", "*.test.mjs", "*.test.cjs"]


def test_template_requires_authorized_unchanged_content(tmp_path):
    path = "tests/test_smoke.py"
    file = tmp_path / path
    file.parent.mkdir()
    file.write_text(planner.v2.load_profile()["initial_files"][path])
    evidence = dict(planner.v2.source_evidence(tmp_path), authorized=True)
    assert planner._placeholders(evidence) == {path}
    assert planner._placeholders(dict(evidence, evidence=[])) == {path}
    assert not planner._placeholders(dict(evidence, authorized=False))
    context = dict(POLICY, placeholder_files=[path])
    assert not planner._task_commands("L1", ROWS, {path}, context)
    assert planner._task_commands("L1", [dict(ROWS[0], write_set=[path])], {path}, context)
    file.write_text("def test_sum():\n    assert sum([1, 2]) == 3\n")
    assert not planner._placeholders(dict(planner.v2.source_evidence(tmp_path), authorized=True))


@pytest.mark.parametrize("cmd,reason", [
    (["pytest", "-q"], "占位"),
    (["pytest tests/test_smoke.py"], "占位"),
    (["node", "-e", "0"], "内联"),
])
def test_check_rejects_unproven_business_commands(cmd, reason):
    smoke = "tests/test_smoke.py"
    check = dict(cmd=cmd, pass_criteria="断言重开后仍能读取保存的记录", from_criterion="AC-001")
    errors = planner.check_errors(
        package_code="W1", assigned=[dict(local_code="L1", acceptance_indexes=["AC-001"])],
        bindings=ROWS[:1], checks=[dict(task_code="L1", acceptance=[check])], registry={},
        acceptance_index=[dict(index="AC-001", text="重开后仍能读取保存的记录")],
        baseline_files={smoke}, placeholders={smoke})
    assert reason in str(errors)


@pytest.mark.asyncio
async def test_impossible_binding_never_invokes_checks(tmp_path, monkeypatch):
    calls = []
    invoke = planner._invoke_substage
    policy = dict(planner.v2._command_context(), allowed_command_prefixes=[" ".join(COMMAND)])
    monkeypatch.setattr(planner.v2, "_command_context", lambda: policy)

    async def observe(**kwargs):
        calls.append(kwargs["substage"])
        return await invoke(**kwargs)

    monkeypatch.setattr(planner, "_invoke_substage", observe)
    adapted = planner.v21_controlled_payloads(dict(
        understanding=protocol._understanding(), strategy=protocol._strategy(), packages=protocol._packages(),
        tasks=protocol._task_outputs(), product_review=protocol._product_review(),
        technical_review=protocol._technical_review()), design=protocol.DESIGN)
    responses = {f"planning_v2_{key}": [value] * 3 for key, value in adapted.items()}
    app, bench, _ = protocol._app(tmp_path, responses)
    _, session, run = await protocol._seed_planning_v2(app, bench)
    await protocol.discussion_planning.set_planning_protocol(bench, session, "2.1")
    await protocol.discussion_planning.prepare_run(bench, session)
    assert "05B" in calls and "05C" not in calls
    assert "不可用" in str(run.artifacts["planning_v2"])
    assert not run.tasks


def test_binding_context_is_directional():
    artifact = dict(artifact_id="ART-001", provider_package="W1", consumer_packages=["W2"])
    for package, provide, consume in (("W1", ["ART-001"], []), ("W2", [], ["ART-001"]), ("W3", [], [])):
        assert planner.binding_context(package, [artifact, artifact], {"../private", "/x", "a//b", "ok.py"}) == {
            "may_provide": provide, "may_consume": consume, "baseline_files": ["ok.py"],
        }


@pytest.mark.asyncio
async def test_material_respects_authorization(tmp_path, monkeypatch):
    snapshot = planner.v2._build_planning_manifest_snapshot
    invoke = planner._invoke_substage
    captured = []
    materials = []
    call = planner.v2._call_stage

    async def observe_stage(**kwargs):
        materials.append(kwargs.get("material"))
        return await call(**kwargs)

    async def with_files(*args, **kwargs):
        result = await snapshot(*args, **kwargs)
        result["repository_evidence"] = dict(result["repository_evidence"], authorized=authorized, files=[path])
        return result

    async def observe(**kwargs):
        result = await invoke(**kwargs)
        if kwargs["substage"] == "05B" and kwargs["package"] == "W1":
            captured.append((kwargs["material"], result["input_digest"]))
        return result

    monkeypatch.setattr(planner.v2, "_build_planning_manifest_snapshot", with_files)
    monkeypatch.setattr(planner.v2, "_call_stage", observe_stage)
    monkeypatch.setattr(planner, "_invoke_substage", observe)
    for authorized, path in [(False, "private.py"), (True, "tests/test_records.py"), (True, "tests/test_other.py")]:
        folder = tmp_path / str(len(captured))
        folder.mkdir()
        await protocol.test_explicit_v21_reaches_pending_plan_without_tasks(folder)
        assert materials and "private.py" not in str(materials)
        material, _ = captured[-1]
        assert material["baseline_files"] == ([path] if authorized else [])
        assert "authorized_artifact_ids" not in material
    assert captured[1][1] != captured[2][1]


def test_verification_context_keeps_owner_and_support_distinct():
    approval_order = [
        dict(index="AC-003", text="人工复核结果", manual=True),
        dict(index="AC-002", text="导出结果", manual=False),
        dict(index="AC-001", text="保存后重新打开读取", manual=False),
        dict(index="AC-004", text="筛选结果", manual=False),
    ]
    def verification(index, **extra):
        row = dict(
            acceptance_index=index,
            evidence_kind="完整用户操作",
            environment="python -m pytest",
            data_preparation="准备记录",
            expected_result="看到结果",
            error_detection="断言失败",
            preserved_behaviors=[],
        )
        row.update(extra)
        return row
    approved_strategy_row = verification(
        "AC-001", evidence_kind="模块行为", expected_result="出现成功提示"
    )
    manual_first = verification("AC-003", evidence_kind="人工核实", expected_result="人工确认")
    manual_second = verification("AC-003", evidence_kind="人工核实", expected_result="复核截图")
    verification_rows = [
        verification("AC-004"),
        manual_second,
        approved_strategy_row,
        verification("AC-002"),
        manual_first,
    ]
    assignments = [
        dict(package_code="W4", acceptance_indexes=[], collaborators=[], dependencies=["W1"]),
        dict(package_code="W5", acceptance_indexes=["AC-004", "AC-003"], collaborators=["W1"]),
        dict(package_code="W2", acceptance_indexes=[], collaborators=["W1"]),
        dict(package_code="W1", acceptance_indexes=["AC-001"], collaborators=["W2"]),
        dict(package_code="W3", acceptance_indexes=["AC-002"], collaborators=[]),
    ]
    owner = planner.verification_context("W1", assignments, verification_rows, approval_order)
    helper = planner.verification_context("W2", assignments, verification_rows, approval_order)
    unrelated = planner.verification_context("W4", assignments, verification_rows, approval_order)
    manual = planner.verification_context("W3", assignments, verification_rows, approval_order)
    mixed = planner.verification_context("W5", assignments, verification_rows, approval_order)
    assert owner["owned_indexes"] == ["AC-001"]
    assert owner["supporting_indexes"] == []
    assert owner["verification_by_index"] == {"AC-001": [approved_strategy_row]}
    assert helper["owned_indexes"] == []
    assert helper["supporting_indexes"] == ["AC-001"]
    assert helper["verification_by_index"]["AC-001"] == [approved_strategy_row]
    assert unrelated["verification_by_index"] == {}
    assert manual["owned_indexes"] == ["AC-002"]
    assert manual["verification_by_index"]["AC-002"] == [verification_rows[3]]
    assert mixed["owned_indexes"] == ["AC-003", "AC-004"]
    assert mixed["supporting_indexes"] == ["AC-001"]
    assert list(mixed["verification_by_index"]) == ["AC-003", "AC-001", "AC-004"]
    assert mixed["verification_by_index"]["AC-003"] == [manual_second, manual_first]


@pytest.mark.asyncio
async def test_05_receives_verification_without_claiming_environment(tmp_path, monkeypatch):
    packages = copy.deepcopy(protocol._packages())
    for assignment in packages["assignments"]:
        if assignment["package_code"] == "W1":
            assignment["acceptance_indexes"] = ["AC-001"]
        elif assignment["package_code"] == "W2":
            assignment["acceptance_indexes"] = []
        elif assignment["package_code"] == "W3":
            assignment["acceptance_indexes"] = ["AC-002"]
    base_strategy = protocol._strategy()
    changed_strategy = copy.deepcopy(base_strategy)
    changed_verification = next(
        row for row in changed_strategy["verification"] if row["acceptance_index"] == "AC-001"
    )
    changed_verification["expected_result"] = "重新打开页面后仍显示刚保存的新标题"
    changed_verification["preserved_behaviors"] = ["既有待办不被清空"]
    base_verification = next(
        row for row in base_strategy["verification"] if row["acceptance_index"] == "AC-001"
    )

    stages = []
    digests = {}
    call = planner.v2._call_stage
    invoke = planner._invoke_substage

    async def observe_stage(**kwargs):
        if kwargs["stage_code"] in {"05A", "05B", "05C"}:
            material = kwargs.get("material") or {}
            if material.get("package_code") == "W2":
                stages.append((kwargs["stage_code"], copy.deepcopy(material)))
        return await call(**kwargs)

    async def observe_invoke(**kwargs):
        result = await invoke(**kwargs)
        if kwargs.get("substage") in {"05A", "05B", "05C"} and kwargs.get("package") == "W2":
            digests[kwargs["substage"]] = result.get("input_digest")
        return result

    monkeypatch.setattr(planner.v2, "_call_stage", observe_stage)
    monkeypatch.setattr(planner, "_invoke_substage", observe_invoke)

    async def run_plan(folder, strategy):
        folder.mkdir()
        stages.clear()
        digests.clear()
        adapted = planner.v21_controlled_payloads(dict(
            understanding=protocol._understanding(), strategy=strategy, packages=packages,
            tasks=protocol._task_outputs(), product_review=protocol._product_review(),
            technical_review=protocol._technical_review()), design=protocol.DESIGN)
        responses = {f"planning_v2_{key}": [value] for key, value in adapted.items()}
        responses["planning_v2_06_product"] = [adapted["product_review"]]
        responses["planning_v2_07_technical"] = [adapted["technical_review"]]
        app, bench, _ = protocol._app(folder, responses)
        _, session, run = await protocol._seed_planning_v2(app, bench)
        await protocol.discussion_planning.set_planning_protocol(bench, session, "2.1")
        await protocol.discussion_planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", {
            "message": state.get("message"),
            "errors": state.get("errors"),
            "stage_errors": {
                key: value.get("errors")
                for key, value in (state.get("stages") or {}).items()
                if isinstance(value, dict) and value.get("errors")
            },
        }
        assert run.gates[-1]["kind"] == "PLAN基线确认"
        assert not run.tasks
        return list(stages), dict(digests)

    first_stages, first_digests = await run_plan(tmp_path / "first", base_strategy)
    assert [stage for stage, _ in first_stages] == ["05A", "05B", "05C"]
    assert set(first_digests) == {"05A", "05B", "05C"}
    responsibility_keys = (
        "owned_indexes", "supporting_indexes", "verification_by_index", "acceptance_catalog",
    )
    expected_view = None
    for stage, material in first_stages:
        view = {key: material.get(key) for key in responsibility_keys}
        if expected_view is None:
            expected_view = view
        assert view == expected_view, stage
        assert material["owned_indexes"] == []
        assert material["supporting_indexes"] == ["AC-001"]
        assert [row["index"] for row in material["acceptance_index"]] == ["AC-001"]
        assert material["verification_by_index"] == {"AC-001": [base_verification]}
        verification_row = material["verification_by_index"]["AC-001"][0]
        for field in (
            "acceptance_index", "evidence_kind", "environment", "data_preparation",
            "expected_result", "error_detection", "preserved_behaviors",
        ):
            assert field in verification_row
        catalog = material["acceptance_catalog"]
        assert catalog["read_only"] is True
        assert catalog["non_claim"] is True
        assert [row["index"] for row in catalog["rows"]] == ["AC-001", "AC-002"]
        assert material.get("baseline_files", []) == []
        blob = json.dumps(material, ensure_ascii=False)
        for forbidden in (
            str(tmp_path), "/Users/", "/private/", "package.json", "node_modules",
            "playwright", "puppeteer", "chromium", "已安装", "installed", "前端", "browser",
        ):
            assert forbidden not in blob, forbidden

    second_stages, second_digests = await run_plan(tmp_path / "second", changed_strategy)
    assert [stage for stage, _ in second_stages] == ["05A", "05B", "05C"]
    assert all(second_digests[stage] != first_digests[stage] for stage in ("05A", "05B", "05C"))
    second_blob = json.dumps([material for _, material in second_stages], ensure_ascii=False)
    assert "重新打开页面后仍显示刚保存的新标题" in second_blob
    assert any(
        material["verification_by_index"]["AC-001"][0]["expected_result"]
        == "重新打开页面后仍显示刚保存的新标题"
        for _, material in second_stages
    )


@pytest.mark.asyncio
async def test_scaffold_and_integration_have_different_completion_evidence(tmp_path, monkeypatch):
    from copy import deepcopy

    packages = deepcopy(protocol._packages())
    w3_assignment = next(row for row in packages["assignments"] if row["package_code"] == "W3")
    added_files = ["tests/page_smoke.test.mjs", "tests/page_flow.test.mjs"]
    w3_assignment["deliverables"].extend(added_files)
    w3_assignment["write_ownership"].extend(added_files)
    tasks = deepcopy(protocol._task_outputs())
    tasks["W3"]["tasks"] = [
        {
            "code": "L1", "title": "scaffold L1", "parent": "", "kind": "scaffold", "module": "M2",
            "sources": ["F1"], "description": "搭建页面并验证局部保存反馈", "inputs": ["C1"],
            "write_set": ["src/app.py", "tests/page_smoke.test.mjs"],
            "outputs": ["src/app.py", "tests/page_smoke.test.mjs"],
            "acceptance": [{"cmd": ["node", "--test", "tests/page_smoke.test.mjs"],
                            "pass_criteria": "局部行为检查通过", "from_criterion": "AC-002"}],
            "depends_on": [], "points": 1, "priority": "P0", "role": "coder",
        },
        {
            "code": "L2", "title": "integration L2", "parent": "", "kind": "integration", "module": "M2",
            "sources": ["F1"], "description": "接通完整页面动作并验证重新打开读取", "inputs": ["src/app.py"],
            "write_set": ["tests/page_flow.test.mjs"], "outputs": ["tests/page_flow.test.mjs"],
            "acceptance": [{"cmd": ["node", "--test", "tests/page_flow.test.mjs"],
                            "pass_criteria": "完整页面流程检查通过", "from_criterion": "AC-002"}],
            "depends_on": ["L1"], "points": 1, "priority": "P0", "role": "coder",
        },
    ]
    adapted = planner.v21_controlled_payloads(dict(
        understanding=protocol._understanding(), strategy=protocol._strategy(), packages=packages,
        tasks=tasks, product_review=protocol._product_review(),
        technical_review=protocol._technical_review()), design=protocol.DESIGN)
    product_review = deepcopy(adapted["product_review"])
    for row in product_review.get("coverage") or []:
        for field in ("task_codes", "implementation_task_codes"):
            row[field] = ["W3-02" if code == "W3-01" else code for code in (row.get(field) or [])]
    technical_review = deepcopy(adapted["technical_review"])
    for row in technical_review.get("coverage") or []:
        row["task_codes"] = ["W3-02" if code == "W3-01" else code for code in (row.get("task_codes") or [])]
    responses = {f"planning_v2_{key}": [value] for key, value in adapted.items()}
    responses["planning_v2_06_product"] = [product_review]
    responses["planning_v2_07_technical"] = [technical_review]
    materials = []
    call = planner.v2._call_stage

    async def observe(**kwargs):
        material = kwargs.get("material") or {}
        if kwargs.get("stage_code") == "05C":
            materials.append((material.get("package_code"), deepcopy(material)))
        return await call(**kwargs)

    monkeypatch.setattr(planner.v2, "_call_stage", observe)
    app, bench, _ = protocol._app(tmp_path, responses)
    _, session, run = await protocol._seed_planning_v2(app, bench)
    await protocol.discussion_planning.set_planning_protocol(bench, session, "2.1")
    await protocol.discussion_planning.prepare_run(bench, session)
    state = run.artifacts["planning_v2"]
    assert state["status"] == "passed", {
        "message": state.get("message"),
        "errors": state.get("errors"),
        "stage_errors": {
            key: value.get("errors") for key, value in (state.get("stages") or {}).items()
            if isinstance(value, dict) and value.get("errors")
        },
    }
    assert run.gates[-1]["kind"] == "PLAN基线确认"
    assert not run.tasks
    by_package = dict(materials)
    page_test = "tests/page_flow.test.mjs"
    w3 = by_package["W3"]
    assert page_test not in w3["files_available_at_completion"]["L1"]
    assert page_test in w3["planned_files_by_task"]["L2"]
    assert page_test not in w3["baseline_files"]
    assert ["node", "--test", page_test] in w3["command_candidates_by_task"]["L2"]
    assert page_test not in by_package["W1"]["files_available_at_completion"]["L1"]
    for task_code in ("L1", "L2"):
        assert w3["task_verification_context"][task_code] == {
            "related_indexes": ["AC-002"], "owned_indexes": [], "supporting_indexes": ["AC-002"],
        }


@pytest.mark.asyncio
async def test_missing_check_and_missing_environment_route_separately(tmp_path, monkeypatch):
    from copy import deepcopy

    def adapted_fixture():
        adapted = planner.v21_controlled_payloads(dict(
            understanding=protocol._understanding(), strategy=protocol._strategy(), packages=protocol._packages(),
            tasks=protocol._task_outputs(), product_review=protocol._product_review(),
            technical_review=protocol._technical_review()), design=protocol.DESIGN)
        responses = {f"planning_v2_{key}": [value] for key, value in adapted.items()}
        responses["planning_v2_06_product"] = [adapted["product_review"]]
        responses["planning_v2_07_technical"] = [adapted["technical_review"]]
        return adapted, responses

    original_call = planner.v2._call_stage

    async def run_case(folder, responses):
        calls = []

        async def observe(**kwargs):
            material = kwargs.get("material") or {}
            if kwargs.get("stage_code") in {"05A", "05B", "05C"}:
                calls.append((material.get("package_code"), kwargs["stage_code"]))
            return await original_call(**kwargs)

        monkeypatch.setattr(planner.v2, "_call_stage", observe)
        folder.mkdir()
        app, bench, _ = protocol._app(folder, responses)
        _, session, run = await protocol._seed_planning_v2(app, bench)
        await protocol.discussion_planning.set_planning_protocol(bench, session, "2.1")
        await protocol.discussion_planning.prepare_run(bench, session)
        return run.artifacts.get("planning_v2") or {}, run, calls

    # Missing current test entry, allowed to add: return to 05B for this package only.
    adapted, responses = adapted_fixture()
    corrected = deepcopy(adapted["bindings:W1"])
    for field in ("write_set", "outputs"):
        corrected["bindings"][0][field].append(TEST)
    responses["planning_v2_bindings:W1"].append(corrected)
    issue_05b = dict(stage="05B", object_id="L1", missing="缺少独立持久化测试入口", impact="无法验证保存后重新读取")
    checks = deepcopy(adapted["acceptance:W1"])
    checks["checks"][0]["acceptance"][0]["cmd"] = COMMAND
    responses["planning_v2_acceptance:W1"] = [{"upstream_issue": issue_05b}, checks]
    state, run, calls = await run_case(tmp_path / "case_05b", responses)
    assert state["status"] == "passed", state.get("errors")
    assert run.gates[-1]["kind"] == "PLAN基线确认"
    assert not run.tasks
    for package in ("W1", "W2", "W3"):
        package_stages = [stage for pkg, stage in calls if pkg == package]
        if package == "W1":
            assert package_stages == ["05A", "05B", "05C", "05B", "05C"]
        else:
            assert package_stages == ["05A", "05B", "05C"]

    # Missing task responsible for the action: return to 05A without regenerating siblings.
    adapted, responses = adapted_fixture()
    repaired_intents = deepcopy(adapted["intents:W3"])
    repaired_intents["tasks"][0]["description"] = "页面接通保存、重新打开读取与展示，并承担完整页面动作验收"
    repaired_intents["tasks"][0]["done"] = "重新打开页面后读取并显示刚保存记录"
    responses["planning_v2_intents:W3"] = [adapted["intents:W3"], repaired_intents]
    issue_05a = dict(stage="05A", object_id="L1", missing="缺少页面重新打开后完整用户操作验证任务", impact="无法提供页面集成验收证据")
    responses["planning_v2_acceptance:W3"] = [{"upstream_issue": issue_05a}, adapted["acceptance:W3"]]
    state, run, calls = await run_case(tmp_path / "case_05a", responses)
    assert state["status"] == "passed", state.get("errors")
    assert run.gates[-1]["kind"] == "PLAN基线确认"
    assert not run.tasks
    for package in ("W1", "W2", "W3"):
        package_stages = [stage for pkg, stage in calls if pkg == package]
        if package == "W3":
            assert package_stages == ["05A", "05B", "05C", "05A", "05B", "05C"]
        else:
            assert package_stages == ["05A", "05B", "05C"]
    assert "页面接通保存、重新打开读取与展示，并承担完整页面动作验收" in str(state.get("packages") or state)

    # Planned file but no approved execution conditions: preserve the real blocker.
    adapted, responses = adapted_fixture()
    blocker = {
        "code": "ENVIRONMENT_MISMATCH",
        "evidence": ["当前仅获准 python/node，没有获准的浏览器或页面驱动执行入口", "计划中的页面验收测试在执行前无法获准浏览器运行条件"],
        "impact": "无法验证刷新或重新打开页面后的完整用户操作",
        "needed": "提供已批准的浏览器或等价页面执行入口",
        "owner": "用户",
    }
    responses["planning_v2_acceptance:W3"] = [{
        "status": "blocked", "blockers": [blocker], "checks": [],
    }]
    state, run, calls = await run_case(tmp_path / "case_env", responses)
    assert state["status"] != "passed"
    assert "ENVIRONMENT_MISMATCH" in str(state.get("blockers") or state)
    assert [stage for pkg, stage in calls if pkg == "W3"] == ["05A", "05B", "05C"]
    assert [stage for pkg, stage in calls if pkg == "W1"] == ["05A", "05B", "05C"]
    assert [stage for pkg, stage in calls if pkg == "W2"] == ["05A", "05B", "05C"]
    assert not run.tasks
