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
    monkeypatch.setattr(planner, "_invoke_substage", observe)
    for authorized, path in [(False, "private.py"), (True, "tests/test_records.py"), (True, "tests/test_other.py")]:
        folder = tmp_path / str(len(captured))
        folder.mkdir()
        await protocol.test_explicit_v21_reaches_pending_plan_without_tasks(folder)
        material, _ = captured[-1]
        assert material["baseline_files"] == ([path] if authorized else [])
        assert "authorized_artifact_ids" not in material
    assert captured[1][1] != captured[2][1]
