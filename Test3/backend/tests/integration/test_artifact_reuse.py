from __future__ import annotations

import copy

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.orchestrator.classify import classify, failure_signature
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.tools.sandbox import command_executable
from app.workflow.artifact_reuse import ReuseNotProven, collect_existing_outputs
from app.workflow.completion import verify_task_completion
from app.workflow.rework.failures import authorize_recovery, inspect_failed_run
from app.workflow.rework.service import ReworkService
from app.workspace.gitops import commit, create_worktree
from app.workspace.projects import checked_git

TEST = "const {test}=require('node:test');const assert=require('node:assert/strict');test('real sum',()=>assert.equal(require('../src/sum.cjs')(2,3),5));\n"


@pytest.fixture
async def reuse_env(tmp_path):
    provider = ScriptedProvider([])
    bench = Workbench(Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path / "data",
                      execution_policy=ExecutionPolicy(local_execution_authorized=True), project_auto_push=False)
    run = bench.create_run(bench.create_project("reuse outputs")["id"], "verify existing sum")
    card = TaskCard(code="T01", title="test existing implementation", kind="test", role="tester", module="M1", sources=["F1"],
                    description="Verify sum(2,3)=5 by importing the real module", inputs=["src/sum.cjs"],
                    write_set=["tests/sum.test.cjs"], outputs=["tests/sum.test.cjs"], points=1, priority="P0",
                    acceptance=[{"cmd": ["node", "--test", "tests/sum.test.cjs"], "pass_criteria": "actual assertions pass", "from_criterion": "F1"}])
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    run.limits["orchestrator"]["max_repair_rounds"] = 1
    bench._materialize_tasks(run)
    repo = bench._ensure_run_repo(run)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "src/sum.cjs").write_text("module.exports=(a,b)=>a+b;\n")
    (repo / "tests/sum.test.cjs").write_text(TEST)
    commit(repo, "upstream already supplies implementation and tests")
    provider.queue.clear()
    try:
        yield bench, run, repo, provider
    finally:
        await bench.close()


async def test_negative_grep_can_reuse_existing_output_with_raw_exit_evidence(reuse_env):
    if not command_executable("grep"):
        pytest.skip("grep is unavailable")
    bench, run, repo, provider = reuse_env
    check = {"cmd": ["grep", "-c", "onclick", "tests/sum.test.cjs"],
             "pass_criteria": "命令退出码非 0（无匹配）", "from_criterion": "F1"}
    run.artifacts["plan"]["tasks"][0]["acceptance"].append(check)
    run.tasks["T01"]["card"]["acceptance"] = list(run.artifacts["plan"]["tasks"][0]["acceptance"])
    provider.queue.extend([{"done": True, "summary": "reuse existing tests", "files": ["tests/sum.test.cjs"]},
                           {"verdict": "pass", "issues": []}])
    assert (await bench.execute_task(run, "T01"))["state"] == "done"
    task = run.tasks["T01"]
    evidence = task["attempt"]["artifact_reuse"]["commands"][-1]
    assert evidence["exit_code"] == 0 and evidence["process_exit_code"] == 1
    assert verify_task_completion(run, task, task["attempt"], expected_repo=repo).ok


async def test_real_existing_outputs_pass_checks_review_and_completion_without_new_commit(reuse_env):
    bench, run, repo, provider = reuse_env
    head = checked_git(repo, "rev-parse", "HEAD")
    provider.queue.extend([{"done": True, "summary": "reuse existing tests", "files": ["tests/sum.test.cjs"]}, {"verdict": "pass", "issues": []}])
    assert (await bench.execute_task(run, "T01"))["state"] == "done"
    task = run.tasks["T01"]
    assert checked_git(repo, "rev-parse", "HEAD") == head
    assert task["attempt"]["artifact_reuse"]["artifacts"][0]["path"] == "tests/sum.test.cjs"
    report = verify_task_completion(run, task, task["attempt"], expected_repo=repo)
    assert report.ok, report.as_dict()
    assert report.changed == []
    assert report.write_set_hit == ["tests/sum.test.cjs"]
    review_material = "\n".join(m["content"] for c in provider.calls for m in c["messages"] if m["role"] == "user")
    assert '<资料 name="reused_artifacts">' in review_material
    assert '<资料 name="execution_policy">' in review_material
    assert "real sum" in review_material
    assert any(e["kind"] == "review" and e["summary"] == "pass" for e in task["evidence"])
    unproven = copy.deepcopy(task["attempt"])
    unproven.pop("artifact_reuse")
    assert not verify_task_completion(run, task, unproven, expected_repo=repo).ok
    for key, value in [("review_passed", False), ("card_hash", "wrong"), ("commands", [])]:
        invalid = copy.deepcopy(task["attempt"])
        invalid["artifact_reuse"][key] = value
        assert not verify_task_completion(run, task, invalid, expected_repo=repo).ok
    (repo / "tests/sum.test.cjs").write_text(TEST + "// changed after acceptance\n")
    commit(repo, "another task changed output")
    assert not verify_task_completion(run, task, task["attempt"], expected_repo=repo).ok


@pytest.mark.parametrize("failure", ["missing", "empty", "assertion", "skipped", "review"])
async def test_reuse_does_not_hide_missing_outputs_failed_checks_or_rejected_review(reuse_env, failure):
    bench, run, repo, provider = reuse_env
    if failure == "missing":
        (repo / "tests/sum.test.cjs").unlink()
    elif failure == "empty":
        (repo / "tests/sum.test.cjs").write_text("")
    elif failure == "assertion":
        (repo / "src/sum.cjs").write_text("module.exports=()=>4;\n")
    elif failure == "skipped":
        (repo / "tests/sum.test.cjs").write_text("require('node:test').test.skip('not checked',()=>{});\n")
    commit(repo, "negative fixture")
    provider.queue.extend([{"done": True, "summary": "claims done", "files": ["tests/sum.test.cjs"]},
                           {"verdict": "fail", "issues": [{"text": "coverage inadequate", "kind": "缺陷", "blocking": True}]}])
    await bench.execute_task(run, "T01")
    task = run.tasks["T01"]
    assert task["state"] != "done"
    assert not task["attempt"].get("artifact_reuse")
    if failure in {"missing", "assertion", "review"}:
        problems = (await ReworkService(bench).list_for_run(run.id))["items"]
        assert problems[0]["kind"] == "implementation_defect"


async def test_output_provenance_rejects_stale_local_and_outside_files(reuse_env):
    bench, run, repo, _provider = reuse_env
    card = run.tasks["T01"]["card"]
    source = checked_git(repo, "rev-parse", "HEAD")
    assert collect_existing_outputs(repo, repo, card, source, source, source)
    for path in ["../escape", "tests", "README.md"]:
        with pytest.raises(ReuseNotProven):
            collect_existing_outputs(repo, repo, {**card, "outputs": [path]}, source, source, source)
    (repo / "tests/sum.test.cjs").write_text(TEST + "// uncommitted\n")
    with pytest.raises(ReuseNotProven):
        collect_existing_outputs(repo, repo, card, source, source, source)
    current = commit(repo, "changed in integration")
    with pytest.raises(ReuseNotProven):
        collect_existing_outputs(repo, repo, card, source, current, current)


async def test_parallel_integration_cannot_make_reuse_review_stale(reuse_env):
    bench, run, repo, provider = reuse_env
    provider.queue.extend([{"done": True, "summary": "already tested", "files": ["tests/sum.test.cjs"]}, {"verdict": "pass", "issues": []}])
    original = provider.next_item

    def changed_during_review(slot, messages, **kwargs):
        item = original(slot, messages, **kwargs)
        if isinstance(item, dict) and item.get("verdict") == "pass":
            (repo / "tests/sum.test.cjs").write_text(TEST + "// another accepted task changed this file\n")
            commit(repo, "concurrent integration")
        return item

    provider.next_item = changed_during_review
    await bench.execute_task(run, "T01")
    assert run.tasks["T01"]["state"] != "done"
    assert "产物发生变化" in run.tasks["T01"]["last_error"]
    assert not run.tasks["T01"]["attempt"].get("artifact_reuse")


async def test_historical_false_plan_gap_becomes_retry_without_closing_or_running_task(reuse_env):
    bench, run, repo, _provider = reuse_env
    task = run.tasks["T01"]
    bench._set_state(run, task, "scheduled")
    branch = bench._task_branch(run, "T01")
    bench._begin_attempt(run, task, "T01", repo=repo, branch=branch)
    create_worktree(repo, bench.run_directory(run) / "wt/T01", branch)
    await bench._finish_failure(run, task, TaskCard.model_validate(task["card"]), "任务描述问题", "没有真实文件产出", {})
    bench._finish_attempt(run, "T01")
    before = copy.deepcopy(task["attempt_history"])
    task["tokens_used"] = 123
    run.tokens_used = 456
    inspected = await inspect_failed_run(bench, run)
    assert len(inspected["corrected"]) == 1
    service = ReworkService(bench)
    rows = (await service.list_for_run(run.id))["items"]
    assert len(rows) == 1 and rows[0]["kind"] == "environment_failure"
    assert rows[0]["workflow_state"] in {"planned", "needs_decision"}
    assert rows[0]["route_plan"]["route"] == "environment_retry"
    assert task["state"] == "needs_human"
    assert task["attempt_history"] == before
    assert task["tokens_used"] == 123 and run.tokens_used == 456
    assert not any(g["kind"] == "重排提案" and g["status"] == "pending" for g in run.gates)
    again = await inspect_failed_run(bench, run)
    assert again["corrected"] == inspected["corrected"]
    assert len((await service.list_for_run(run.id))["items"]) == 1
    await authorize_recovery(bench, run)  # Test human confirmation, no driver execution.
    assert (await service.get(rows[0]["problem_id"]))["problem"]["workflow_state"] == "fixing"
    assert not bench.automation.tasks and not bench.automation.leases


async def test_repeated_assertion_failure_does_not_invent_plan_gap(reuse_env):
    bench, run, _repo, _provider = reuse_env
    task = run.tasks["T01"]
    bench._set_state(run, task, "scheduled")
    task["signatures"] = [failure_signature("assertion failed")]
    assert classify({"exit_code": 1, "same_signature": True}) == "代码缺陷"
    await bench._finish_failure(run, task, TaskCard.model_validate(task["card"]), "代码缺陷", "assertion failed", {})
    assert (await ReworkService(bench).list_for_run(run.id))["items"][0]["kind"] == "implementation_defect"


async def test_http_owner_can_resume_corrected_failure_without_another_plan_revision(tmp_path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from app.main import create_app
    from tests.e2e.test_project_automation import FILES, body, setup

    bench, run, _project, gate, provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "owner approved original plan"})
        repo = bench._ensure_run_repo(run)
        for name, content in FILES.items():
            target = repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        commit(repo, "existing upstream outputs")
        task = run.tasks["T01"]
        bench._set_state(run, task, "scheduled")
        branch = bench._task_branch(run, "T01")
        bench._begin_attempt(run, task, "T01", repo=repo, branch=branch)
        create_worktree(repo, bench.run_directory(run) / "wt/T01", branch)
        await bench._finish_failure(run, task, TaskCard.model_validate(task["card"]), "任务描述问题", "没有真实文件产出", {})
        bench._finish_attempt(run, "T01")
        task["tokens_used"] = run.tokens_used = 123
        provider.queue.clear()
        executions = []

        async def no_execution(_run):
            executions.append(_run.id)

        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            inspection = await client.post(f"/api/runs/{run.id}/reworks/inspect", headers={"X-Actor": "owner"})
            assert inspection.status_code == 200, inspection.text
            assert len(inspection.json()["corrected"]) == 1
            assert not executions
            resumed = await client.post(f"/api/runs/{run.id}/automation/start", json={**body(run, gate), "resume_failed_tasks": True})
            assert resumed.status_code == 200, resumed.text
            await bench.automation.tasks[run.id]
        assert task["state"] == "pending"
        assert task["tokens_used"] == run.tokens_used == 123
        assert len(task["attempt_history"]) == 1
        assert not provider.calls
    finally:
        await bench.close()
