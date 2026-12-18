from types import SimpleNamespace

import pytest

from app.execution.baseline import hash_artifact
from app.tools.taskset import SearchStalled, TaskToolset
from app.workflow.rework.plan_repair import repair_plan_dependencies
from app.workflow.rework.task_revision import TaskRevisionPatch, build_revision, carry_unchanged_credits
from app.workspace.gitops import create_worktree, init_repo_sync, sync_approved_plan
from app.workspace.projects import checked_git
from tests.unit.test_recovery_plan_dependencies import recovery_design, recovery_graph


def setup_graph():
    graph, _ = repair_plan_dependencies(recovery_graph(), recovery_design())
    source, consumer = graph.tasks[:2]
    consumer.sources.append("C2")
    consumer.inputs.append(source.outputs[0])
    consumer.write_set.append("tests/a.test.js")
    tasks = {task.code: {"card": task.model_dump(), "state": "done"} for task in graph.tasks}
    tasks["BUSINESS"]["state"] = "needs_human"
    design = {"interfaces": [{"code": "C2", "provider": "M1", "consumers": ["M3"]}]}
    run = SimpleNamespace(tasks=tasks, artifacts={"design": design})
    bench = SimpleNamespace(_whitelist=lambda: ["node"], _forbidden=lambda: [])
    patch = dict(task_code=consumer.code, expected_card_hash=hash_artifact(consumer.model_dump()))
    return graph, run, bench, patch


def test_new_provider_only_blocks_consumer_and_is_stable_on_next_preflight():
    graph, run, bench, args = setup_graph()
    original = graph.model_dump()
    args["provider_repair"] = dict(interface="C2", path="src/storage.js", test_file="tests/restore.test.js",
                                   description="restore records without partial data loss")
    changes = build_revision(bench, run, graph, TaskRevisionPatch(**args), "contract gap")
    assert [c["task_code"] for c in changes] == ["CORE-R1", "BUSINESS"]
    assert graph.tasks[-1].depends_on == ["CORE"]
    assert graph.tasks[-1].write_set == ["src/storage.js", "tests/restore.test.js"]
    assert graph.tasks[1].depends_on == ["CORE", "CORE-R1"]
    assert graph.tasks[0].model_dump() == original["tasks"][0]
    assert not repair_plan_dependencies(graph, recovery_design())[1]
    assert len(run.tasks) == len(original["tasks"])
    original_hash = hash_artifact(original)
    run.artifacts["task_budget_extensions"] = [
        dict(task_code="CORE", additional_tokens=400, plan_hash=original_hash, actor="owner", decision_id="keep-core"),
        dict(task_code="BUSINESS", additional_tokens=400, plan_hash=original_hash, actor="owner", decision_id="drop-business"),
    ]
    carry_unchanged_credits(run, original, graph.model_dump(), confirmed=True)
    carry_unchanged_credits(run, original, graph.model_dump(), confirmed=True)
    carried = [item for item in run.artifacts["task_budget_extensions"] if item.get("carried_from_plan")]
    assert [item["task_code"] for item in carried] == ["CORE"]
    assert all(
        item["task_code"] != "BUSINESS" or item["plan_hash"] == original_hash
        for item in run.artifacts["task_budget_extensions"]
    )


@pytest.mark.parametrize("path", ["src/unknown.js", "src/../storage.js", "src/*.js", ".env", "tests/a.test.js"])
def test_production_change_requires_a_completed_declared_direct_input(path):
    graph, run, bench, args = setup_graph()
    with pytest.raises(ValueError):
        build_revision(bench, run, graph, TaskRevisionPatch(**args, input_file=path), "bad")
    run.tasks["CORE"]["state"] = "running"
    with pytest.raises(ValueError):
        build_revision(bench, run, graph, TaskRevisionPatch(**args, input_file="src/storage.js"), "bad")


def test_missing_interface_must_match_design():
    graph, run, bench, args = setup_graph()
    spec = dict(interface="C5", path="src/storage.js", test_file="tests/restore.test.js",
                description="restore records without partial data loss")
    with pytest.raises(ValueError, match="提供方"):
        build_revision(bench, run, graph, TaskRevisionPatch(**args, provider_repair=spec), "bad")


def test_repeat_check_is_not_a_revision_and_input_change_keeps_assertions():
    graph, run, bench, args = setup_graph()
    checks = graph.tasks[1].acceptance
    with pytest.raises(ValueError, match="没有发生实际修改"):
        build_revision(bench, run, graph, TaskRevisionPatch(**args, acceptance=checks * 2), "duplicate")
    checks = checks * 3 + [checks[0].model_copy(update={"pass_criteria": "new assertion"})]
    patch = TaskRevisionPatch(**args, input_file="src/storage.js", acceptance=checks)
    build_revision(bench, run, graph, patch, "review input scope")
    assert "src/storage.js" in graph.tasks[1].write_set
    assert len(graph.tasks[1].acceptance) == 1
    assert graph.tasks[1].acceptance[0].pass_criteria == "passes；new assertion"


async def test_repeated_doc_search_stops_but_real_progress_resets(tmp_path, monkeypatch):
    async def ok(*args, **kwargs):
        return {"ok": True}
    monkeypatch.setattr("app.tools.taskset.run_command", ok)
    tools = TaskToolset(tmp_path, ["a.js"], whitelist=["grep"], timeout=2, env_allow=[], truncate=400,
                        request_revision=lambda _: None)
    search = {"cmd": ["grep", "x", "docs/runs/test/PLAN.json"]}
    for _ in range(4):
        result = await tools.execute("run_command", search)
    assert "请停止" in result["error"]
    await tools.execute("write_file", {"path": "a.js", "content": "progress"})
    for _ in range(7):
        await tools.execute("run_command", search)
    with pytest.raises(SearchStalled):
        await tools.execute("run_command", search)


def test_sync_only_run_plan_preserves_unrelated_changes_and_refuses_dirty_plan(tmp_path):
    repo, wt = tmp_path / "repo", tmp_path / "run"
    rel = "docs/runs/id/PLAN.json"
    init_repo_sync(repo, {rel: "{}", "source.js": "base"})
    create_worktree(repo, wt, "run/id/main")
    (wt / "source.js").write_text("new")
    checked_git(wt, "add", "source.js")
    plan = {"tasks": []}
    assert sync_approved_plan(wt, "id", plan, hash_artifact(plan))
    assert checked_git(wt, "diff", "--cached", "--name-only") == "source.js"
    assert not sync_approved_plan(wt, "id", plan, hash_artifact(plan))
    (wt / rel).write_text("user edits")
    with pytest.raises(RuntimeError, match="保留现场"):
        sync_approved_plan(wt, "id", plan, hash_artifact(plan))
    assert (wt / rel).read_text() == "user edits"


def test_existing_input_mismatch_creates_isolated_coder_fix_for_tester():
    graph, run, bench, args = setup_graph()
    owner, consumer = graph.tasks[:2]
    owner.sources.append("C2")
    run.tasks[owner.code]["card"] = owner.model_dump()
    consumer.role = "tester"
    args.update(expected_card_hash=hash_artifact(consumer.model_dump()), contract_repair={
        "path": "src/storage.js", "test_file": "tests/compat.test.js",
        "description": "Fix round-trip compatibility, preserve original formats.",
    })
    original = list(consumer.write_set)
    build_revision(bench, run, graph, TaskRevisionPatch(**args), "incompatible data")
    assert graph.tasks[1].write_set == original
    assert graph.tasks[1].depends_on[-1] == "CORE-R1"
    repair = graph.tasks[-1]
    assert repair.role == "coder" and repair.depends_on == ["CORE"]
    assert repair.write_set == ["src/storage.js", "tests/compat.test.js"]
    assert repair.acceptance[:-1] == owner.acceptance
    assert not repair_plan_dependencies(graph, recovery_design())[1]
    second = consumer.model_copy(update={"code": "OTHER"})
    graph.tasks.append(second)
    other = TaskRevisionPatch(**{**args, "task_code": second.code, "expected_card_hash": hash_artifact(second.model_dump())})
    changes = build_revision(bench, run, graph, other, "same cause")
    assert [c["task_code"] for c in changes] == ["OTHER"]
    assert graph.tasks[-1].depends_on[-1] == "CORE-R1"
    assert sum(c.code == "CORE-R1" for c in graph.tasks) == 1


async def test_rejected_revisions_stop_with_evidence_instead_of_using_every_step(tmp_path):
    def reject(_):
        raise ValueError("wrong provider")

    tools = TaskToolset(tmp_path, ["test.js"], whitelist=["node"], timeout=2, env_allow=[], truncate=400,
                        request_revision=reject)
    for _ in range(2):
        denial = await tools.execute("request_task_revision", {"reason": "round trip failed"})
        assert denial["denied"] and "contract_repair" in denial["recovery"]
    with pytest.raises(SearchStalled, match="round trip failed"):
        await tools.execute("request_task_revision", {"reason": "round trip failed"})


def test_followup_can_update_an_inherited_test_and_related_integration_waits():
    from app.workflow.rework.task_revision import existing_repairs

    graph, run, bench, args = setup_graph()
    owner, consumer = graph.tasks[:2]
    owner.sources.extend(["F1", "C2"])
    consumer.sources.append("F1")
    consumer.role = "tester"
    args.update(expected_card_hash=hash_artifact(consumer.model_dump()), contract_repair={
        "path": "src/storage.js", "test_file": "tests/compat.test.js",
        "description": "Preserve the complete record when exporting and importing.",
    })
    run.artifacts["spec"] = {"features": [{"code": "F1"}]}
    run.tasks[owner.code]["card"] = owner.model_dump()
    build_revision(bench, run, graph, TaskRevisionPatch(**args), "round trip")
    repair = graph.tasks[-1]
    old = "tests/old.test.js"
    repair.acceptance[0].cmd = ["node", "--test", old]
    run.tasks[repair.code] = {"state": "needs_human", "card": repair.model_dump()}
    sibling = consumer.model_copy(update={"code": "OLD", "outputs": [old], "write_set": [old]})
    run.tasks["OLD"] = {"state": "done", "card": sibling.model_dump()}
    graph.tasks.append(sibling)
    change = build_revision(bench, run, graph, TaskRevisionPatch(
        task_code=repair.code, expected_card_hash=hash_artifact(repair.model_dump()),
        write_set=[*repair.write_set, old]), "adjust old assertion")
    assert change[0]["added"] == ["OLD"]
    assert not repair_plan_dependencies(graph, recovery_design())[1]
    integration = consumer.model_copy(update={"code": "FLOW", "inputs": [], "depends_on": [owner.code]})
    graph.tasks.append(integration)
    assert existing_repairs(run, integration) == [repair.code]
    assert not existing_repairs(run, integration.model_copy(update={"sources": ["F1"]}))
    changes = build_revision(bench, run, graph, TaskRevisionPatch(
        task_code="FLOW", expected_card_hash=hash_artifact(integration.model_dump()),
        wait_for_repair=repair.code), "same feature and contract")
    assert changes[0]["added"] == [repair.code]
    assert graph.tasks[-1].write_set == integration.write_set
