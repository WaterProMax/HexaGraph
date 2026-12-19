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
