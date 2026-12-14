from __future__ import annotations

import copy

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.schemas.docs import SpecDoc, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.rework.failures import inspect_failed_run, record_failure
from app.workflow.rework.service import ReworkService
from tests.unit.test_recovery_plan_dependencies import recovery_design, recovery_graph


async def test_stopped_failure_registers_problem_and_persists_evidence_once(tmp_path):
    bench = Workbench(Gateway(load_models(), ScriptedProvider([])), RoleRegistry(load_roles()), tmp_path,
                      execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True), project_auto_push=False)
    try:
        project = bench.create_project("failed accounting")
        run = bench.create_run(project["id"], "accounting")
        run.artifacts.update(plan=recovery_graph().model_dump(), design=recovery_design().model_dump())
        bench._materialize_tasks(run)
        task = run.tasks["CORE"]
        bench._set_state(run, task, "scheduled")
        await bench._finish_failure(run, task, recovery_graph().tasks[0], "环境故障", "command_unavailable: grep", {})
        await bench._record_execution_failure(run, task, "环境故障", "command_unavailable: grep")
        rows = (await ReworkService(bench).list_for_run(run.id))["items"]
        assert len(rows) == 1
        assert rows[0]["route_plan"]["route"] == "environment_retry"
        assert task["state"] == "failed"
        assert task["evidence"][0]["kind"] == "failure"
    finally:
        await bench.close()


async def test_recovery_inspection_is_idempotent_and_preview_does_not_adopt_or_execute(tmp_path):
    bench = Workbench(Gateway(load_models(), ScriptedProvider([])), RoleRegistry(load_roles()), tmp_path,
                      execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True), project_auto_push=False)
    try:
        project = bench.create_project("accounting plan")
        run = bench.create_run(project["id"], "accounting")
        run.artifacts.update(plan=recovery_graph().model_dump(), design=recovery_design().model_dump())
        bench._materialize_tasks(run)
        plan = copy.deepcopy(run.artifacts["plan"])
        run.tasks["FIXTURE"]["state"] = "done"
        run.tasks["FIXTURE"]["tokens_used"] = 123
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            denied = await client.post(f"/api/runs/{run.id}/reworks/inspect", headers={"X-Bot-Id": "bot"})
            assert denied.status_code == 403
            first = await client.post(f"/api/runs/{run.id}/reworks/inspect", headers={"X-Actor": "owner"})
            assert first.status_code == 200, first.text
            second = await client.post(f"/api/runs/{run.id}/reworks/inspect", headers={"X-Actor": "owner"})
            assert first.json()["plan_problem_id"] == second.json()["plan_problem_id"]
            preview = await client.post(f"/api/problems/{first.json()['plan_problem_id']}/route-preview", json={})
            assert preview.status_code == 200, preview.text
            assert preview.json()["plan"]["route"] == "plan_rework"
            assert len(preview.json()["plan_changes"]) == 3
            assert preview.json()["candidate"] is None
        assert run.artifacts["plan"] == plan
        assert run.tasks["FIXTURE"]["state"] == "done"
        assert run.tasks["FIXTURE"]["tokens_used"] == 123
        assert not run.artifacts.get("workflow_candidates")
    finally:
        await bench.close()


async def test_human_approves_dependency_candidate_without_resetting_tasks_or_costs(tmp_path):
    bench = Workbench(Gateway(load_models(), ScriptedProvider([])), RoleRegistry(load_roles()), tmp_path,
                      execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True), project_auto_push=False)
    try:
        project = bench.create_project("plan adoption")
        run = bench.create_run(project["id"], "accounting")
        run.artifacts.update(
            plan=recovery_graph().model_dump(), design=recovery_design().model_dump(),
            spec=SpecDoc(features=[{"code": "F1", "kind": "功能", "title": "accounting", "acceptance": ["works"], "sources": ["S1"], "priority": "P0"}]).model_dump(),
        )
        for key in ("SPEC", "DESIGN", "PLAN"):
            bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
        old_hashes = dict(run.approved_baseline_hashes)
        bench._materialize_tasks(run)
        run.tasks["FIXTURE"]["state"] = "done"
        run.tasks["FIXTURE"]["tokens_used"] = 123
        run.tasks["BUSINESS"]["tokens_used"] = 987
        run.tasks["BUSINESS"]["attempt_history"] = [{"attempt_id": "old-proof"}]
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            inspected = (await client.post(f"/api/runs/{run.id}/reworks/inspect", headers={"X-Actor": "owner"})).json()
            problem_id = inspected["plan_problem_id"]
            detail = (await client.get(f"/api/problems/{problem_id}")).json()
            decided = await client.post(f"/api/problems/{problem_id}/decisions", headers={"X-Actor": "owner"}, json={
                "expected_revision": detail["problem"]["revision"], "decision": "approve", "reason": "review dependency correction",
            })
            assert decided.status_code == 201, decided.text
            assert run.approved_baseline_hashes == old_hashes
            preview = (await client.post(f"/api/problems/{problem_id}/route-preview", json={})).json()
            assert preview["candidate"]["status"] == "pending"
            approved = await client.post(f"/api/gates/{preview['candidate']['gate_id']}/resolve", json={
                "decision": "approve", "payload": {"reason": "accept reviewed diff"},
                "expected_revision": preview["candidate"]["run_revision"],
            })
            assert approved.status_code == 200, approved.text
        assert run.tasks["BUSINESS"]["card"]["depends_on"] == ["CORE"]
        assert run.tasks["BUSINESS"]["tokens_used"] == 987
        assert run.tasks["BUSINESS"]["attempt_history"] == [{"attempt_id": "old-proof"}]
        assert run.tasks["FIXTURE"]["state"] == "done"
        assert run.tasks["FIXTURE"]["tokens_used"] == 123
        assert run.approved_baseline_hashes["SPEC"] == old_hashes["SPEC"]
        assert run.approved_baseline_hashes["DESIGN"] == old_hashes["DESIGN"]
        assert run.approved_baseline_hashes["PLAN"] != old_hashes["PLAN"]
    finally:
        await bench.close()


@pytest.mark.parametrize("kind,category", [("任务描述问题", "plan_gap"), ("合并冲突", "merge_conflict")])
async def test_inspect_reuses_open_problem_kind_instead_of_reclassifying(tmp_path, kind, category):
    bench = Workbench(Gateway(load_models(), ScriptedProvider([])), RoleRegistry(load_roles()), tmp_path,
                      execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True), project_auto_push=False)
    try:
        project = bench.create_project("inspect reuse")
        run = bench.create_run(project["id"], "accounting")
        card = recovery_graph().tasks[0]
        run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
        bench._materialize_tasks(run)
        task = run.tasks[card.code]
        task.update(
            state="needs_human",
            last_error="acceptance scope is incomplete",
            attempt={"attempt_id": "attempt-1"},
        )
        await record_failure(bench, run, task, kind, "acceptance scope is incomplete")
        first = await inspect_failed_run(bench, run)
        second = await inspect_failed_run(bench, run)
        rows = (await ReworkService(bench).list_for_run(run.id))["items"]
        assert len(rows) == 1
        assert rows[0]["kind"] == category
        assert first["reported"][0]["problem_id"] == second["reported"][0]["problem_id"] == rows[0]["problem_id"]
        assert first["reported"][0].get("duplicate") is True
        assert second["reported"][0].get("duplicate") is True
    finally:
        await bench.close()
