from __future__ import annotations

import copy

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.services.runtime import Workbench
from app.workflow.automation import AutomationError
from app.workflow.rework.failures import record_automation_failure, record_failure
from app.workflow.rework.service import ReworkService
from tests.e2e.test_project_automation import body, setup


async def test_http_preflight_finds_later_invalid_task_before_closing_first_attempt(tmp_path, monkeypatch):
    bench, run, _project, gate, _provider = await setup(tmp_path, two_tasks=True)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        for code, state in (("T01", "ready"), ("T02", "cancelled")):
            attempt = {"attempt_id": f"interrupted-{code}", "status": "started", "baseline_hashes": dict(run.approved_baseline_hashes)}
            run.tasks[code].update(state=state, needs_reconciliation=True, paused=True, attempt=attempt, attempt_history=[copy.deepcopy(attempt)])
        before = copy.deepcopy(run.tasks)
        calls = []
        async def must_not_resolve(*_args, **_kwargs):
            calls.append("resolve")
            raise AssertionError("preflight must run before closing any attempt")
        monkeypatch.setattr(bench, "resolve_reconciliation", must_not_resolve)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start", json={**body(run, gate),
                "resume_failed_tasks": True, "reconcile_obsolete_attempts": True})
        assert response.status_code == 409, response.text
        assert "T02" in response.text and "cancelled" in response.text and "恢复预检查未通过" in response.text
        assert run.tasks == before and calls == []
        assert not bench.automation.tasks and not bench.automation.leases
    finally:
        await bench.close()


async def test_http_recovers_old_attempt_and_budget_stop_through_two_adopted_plan_revisions(tmp_path, monkeypatch):
    from app.execution.baseline import hash_artifact

    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run,gate["id"],"approve",{"reason":"owner approved plan"})
        source = dict(run.approved_baseline_hashes)
        source_plan = copy.deepcopy(run.artifacts["plan"])
        task = run.tasks["T01"]
        task.update(state="needs_human", needs_reconciliation=True, paused=True, tokens_used=123,
            attempt={"attempt_id":"old-source-attempt","status":"started","baseline_hashes":source},
            attempt_history=[{"attempt_id":"old-source-attempt","status":"started","baseline_hashes":source}])
        run.tokens_used = 20_250_105
        run.limits["orchestrator"]["run_token_budget"] = 23_000_000
        run.artifacts["automation"] = {"status":"blocked","error_type":"LocalRunError","phase":"executing_tasks"}
        log = bench.data_dir/"diagnostics"/f"automation-{run.id}.log"
        log.parent.mkdir(exist_ok=True)
        log.write_text(f"time=123 run={run.id} phase=executing_tasks task=\napp.workspace.local_run.LocalRunError: 环境配置已达到本次运行的模型预算\n",encoding="utf-8")
        await record_automation_failure(bench,run,phase="executing_tasks",error_type="LocalRunError",evidence=log)
        run.artifacts["plan_1.0"] = source_plan
        previous, plan = source, source_plan
        candidates = {}
        for name in ("first","second"):
            plan = copy.deepcopy(plan)
            plan["tasks"][0]["description"] += f" owner-approved {name} revision"
            digest = hash_artifact(plan)
            candidates[name] = {"status":"adopted","mode":"task_revision","changed_keys":["PLAN"],"affected":["T01"],
                "parent_approved_baseline_hashes":dict(previous),"hashes":{"PLAN":digest},"documents":{"plan":plan}}
            previous = {**previous,"PLAN":digest}
        run.artifacts.update(plan=plan,workflow_candidates=candidates)
        run.approved_baseline_hashes = previous
        task["card"] = copy.deepcopy(plan["tasks"][0])
        history = copy.deepcopy(task["attempt_history"])
        async def no_execution(_run):
            return
        monkeypatch.setattr(bench.automation,"_drive",no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start",json={**body(run,gate),
                "resume_failed_tasks":True,"reconcile_obsolete_attempts":True})
            assert response.status_code == 200,response.text
        await bench.automation.tasks[run.id]
        assert task["attempt_history"] == history and task["tokens_used"] == 123
        assert task["reconciliation_resolutions"][-1]["approved_plan_chain"] == ["first","second"]
        assert run.tokens_used == 20_250_105 and run.approved_baseline_hashes == previous
        assert not task["needs_reconciliation"] and task["state"] != "done"
        assert task["state"] == "pending"
        assert run.artifacts["recovery_session"]["resume_checks"]
    finally:
        await bench.close()


async def test_http_blocked_task_cannot_enter_whole_run_recovery(tmp_path, monkeypatch):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        task = run.tasks["T01"]
        attempt = {"attempt_id": "blocked-attempt", "status": "started", "baseline_hashes": dict(run.approved_baseline_hashes)}
        task.update(
            state="blocked",
            needs_reconciliation=True,
            paused=True,
            blocked_by=["UPSTREAM"],
            rework_blocked_by=["P-owner"],
            attempt=attempt,
            attempt_history=[copy.deepcopy(attempt)],
        )
        before = copy.deepcopy(run.tasks)
        drive_calls = []

        async def must_not_drive(_run):
            drive_calls.append("drive")
            raise AssertionError("blocked tasks must not start whole-run recovery")

        monkeypatch.setattr(bench.automation, "_drive", must_not_drive)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start", json={
                **body(run, gate), "resume_failed_tasks": True, "reconcile_obsolete_attempts": True,
            })
        assert response.status_code == 409, response.text
        assert "T01" in response.text and "阻塞" in response.text
        assert "返工" in response.text
        assert run.tasks == before
        assert drive_calls == []
        assert not run.artifacts.get("recovery_session")
        assert not bench.automation.tasks and not bench.automation.leases
    finally:
        await bench.close()


async def test_http_resume_allows_downstream_blocked_on_recoverable_task(tmp_path, monkeypatch):
    bench, run, _project, gate, _provider = await setup(tmp_path, two_tasks=True)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        run.tasks["T01"].update(state="needs_human", last_error="plan gap")
        run.tasks["T02"].update(state="blocked", blocked_by=["T01"])
        async def no_execution(_run):
            return
        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start", json={
                **body(run, gate), "resume_failed_tasks": True,
            })
        assert response.status_code == 200, response.text
        await bench.automation.tasks[run.id]
        assert run.tasks["T01"]["state"] == "pending"
        assert run.tasks["T02"]["state"] == "blocked"
    finally:
        await bench.close()


@pytest.mark.parametrize("extra", [
    {"rework_blocked_by": ["P-owner"]},
    {"paused": True},
    {"needs_reconciliation": True},
])
async def test_http_downstream_blocked_with_independent_owner_cannot_enter_whole_run_recovery(tmp_path, monkeypatch, extra):
    bench, run, _project, gate, _provider = await setup(tmp_path, two_tasks=True)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        run.tasks["T01"].update(state="needs_human", last_error="plan gap")
        run.tasks["T02"].update(state="blocked", blocked_by=["T01"], **extra)
        before = copy.deepcopy(run.tasks)
        drive_calls = []

        async def must_not_drive(_run):
            drive_calls.append("drive")
            raise AssertionError("independent blocked owners must not start whole-run recovery")

        monkeypatch.setattr(bench.automation, "_drive", must_not_drive)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start", json={
                **body(run, gate), "resume_failed_tasks": True, "reconcile_obsolete_attempts": True,
            })
        assert response.status_code == 409, response.text
        assert "T02" in response.text and "阻塞" in response.text
        assert run.tasks == before
        assert drive_calls == []
        assert not run.artifacts.get("recovery_session")
        assert not bench.automation.tasks and not bench.automation.leases
    finally:
        await bench.close()


async def test_budget_recovery_requires_explicit_credit_and_preserves_cost_and_attempts(tmp_path, monkeypatch):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        task = run.tasks["T01"]
        task.update(state="needs_human", last_error="token_budget", tokens_used=3_100_000,
                    attempt_history=[{"attempt_id": "historical"}])
        run.tokens_used = 3_100_000
        await record_failure(bench, run, task, "预算不足", "token_budget")
        fields = {k: v for k, v in body(run, gate).items() if k != "confirm_local_execution"}
        with pytest.raises(AutomationError, match="额外任务预算"):
            await bench.automation.start(run, **fields, resume_failed_tasks=True)
        assert task["state"] == "needs_human"
        assert not run.artifacts.get("recovery_session")
        with pytest.raises(AutomationError, match="总预算"):
            await bench.automation.start(run, **fields, resume_failed_tasks=True, additional_task_tokens={"T01": 20_000_000})

        async def no_execution(_run):
            return

        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        await bench.automation.start(run, **fields, resume_failed_tasks=True, additional_task_tokens={"T01": 500_000})
        await bench.automation.tasks[run.id]
        assert task["tokens_used"] == run.tokens_used == 3_100_000
        assert task["attempt_history"] == [{"attempt_id": "historical"}]
        assert bench.task_token_limit(run, task) == 3_500_000
        assert task["state"] == "pending"
        assert run.artifacts["task_budget_extensions"][0]["actor"] == "owner"
        # A saved recovery session outside the trusted driver never exempts an issue.
        assert (await bench.automation._rework_waiting(run))["problems"]
    finally:
        await bench.close()


async def test_unexpected_driver_exception_is_visible_and_does_not_grant_retry(tmp_path):
    bench, run, _project, _gate, _provider = await setup(tmp_path)
    try:
        path = tmp_path / "driver.log"
        path.write_text("isolated diagnostic", encoding="utf-8")
        for _ in range(2):
            await record_automation_failure(bench, run, phase="executing_tasks", error_type="PermissionError", evidence=path)
        rows = (await ReworkService(bench).list_for_run(run.id))["items"]
        assert len(rows) == 1
        assert rows[0]["workflow_state"] == "needs_decision"
        assert rows[0]["evidence_refs"] == [str(path)]
        assert rows[0]["route_plan"]["route"] == "manual_triage"
        assert not bench.automation.leases
    finally:
        await bench.close()


async def test_confirmed_same_baseline_interruption_remains_failed_history(tmp_path, monkeypatch):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        task = run.tasks["T01"]
        attempt = {"attempt_id": "interrupted", "status": "started", "baseline_hashes": dict(run.approved_baseline_hashes)}
        task.update(state="running", needs_reconciliation=True, paused=True, attempt=attempt, attempt_history=[dict(attempt)])

        async def no_execution(_run):
            return

        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        fields = {k: v for k, v in body(run, gate).items() if k != "confirm_local_execution"}
        with pytest.raises(AutomationError, match="人工核实"):
            await bench.automation.start(run, **fields, resume_failed_tasks=True)
        await bench.automation.start(run, **fields, resume_failed_tasks=True, reconcile_obsolete_attempts=True)
        await bench.automation.tasks[run.id]
        assert task["state"] == "pending"
        assert task["attempt"]["status"] == "started"
        assert task["reconciliation_resolutions"][0]["decision"] == "mark_failed_safe_retry"
        assert not task["needs_reconciliation"]
    finally:
        await bench.close()


@pytest.mark.parametrize("approved_revision", [False, True])
@pytest.mark.parametrize("error_type,confirmed,status", [("TimeoutError", False, 409), ("PermissionError", True, 409), ("TimeoutError", True, 200)])
async def test_owner_can_resume_known_timeout_through_http_but_other_unknowns_stay_blocked(tmp_path, monkeypatch, error_type, confirmed, status, approved_revision):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        task = run.tasks["T01"]
        attempt = {"attempt_id": "timeout-attempt", "status": "started", "baseline_hashes": dict(run.approved_baseline_hashes)}
        task.update(state="running", attempt=attempt, attempt_history=[dict(attempt)], tokens_used=123)
        run.tokens_used = 123
        run.artifacts["automation"] = {"status": "blocked", "error_type": error_type, "phase": "executing_tasks", "error": "stopped", "plan_hash": run.approved_baseline_hashes["PLAN"]}
        await record_automation_failure(bench, run, phase="executing_tasks", error_type=error_type, evidence=tmp_path / "driver.log")
        if approved_revision:
            from app.execution.baseline import hash_artifact

            source = dict(run.approved_baseline_hashes)
            old_plan = copy.deepcopy(run.artifacts["plan"])
            new_plan = copy.deepcopy(old_plan)
            new_plan["tasks"][0]["description"] += " owner-approved correction"
            run.artifacts.update(plan=new_plan, **{"plan_1.0": old_plan}, workflow_candidates={"correction": {
                "status": "adopted", "mode": "task_revision", "changed_keys": ["PLAN"], "affected": ["T01"],
                "parent_approved_baseline_hashes": source, "hashes": {"PLAN": hash_artifact(new_plan)}, "documents": {"plan": new_plan},
            }})
            run.approved_baseline_hashes = {**source, "PLAN": hash_artifact(new_plan)}
            task["card"] = copy.deepcopy(new_plan["tasks"][0])

        async def no_execution(_run):
            return

        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            view = (await client.get(f"/api/runs/{run.id}")).json()
            assert view["reconciliation_tasks"] == ["T01"]
            response = await client.post(f"/api/runs/{run.id}/automation/start", json={
                **body(run, gate), "resume_failed_tasks": True, "reconcile_obsolete_attempts": confirmed,
            })
        assert response.status_code == status, response.text
        rows = (await ReworkService(bench).list_for_run(run.id))["items"]
        if status == 200:
            await bench.automation.tasks[run.id]
            assert task["state"] == "pending"
            assert task["tokens_used"] == run.tokens_used == 123
            assert task["attempt"]["status"] == "started"
            assert rows[0]["workflow_state"] == "fixing"  # Not resolved by the click.
            assert run.artifacts["recovery_session"]["resume_checks"][rows[0]["problem_id"]] == ["T01"]
            detail = await ReworkService(bench).get(rows[0]["problem_id"])
            assert detail["decisions"][-1]["actor_kind"] == "human"
            assert not run.artifacts.get("task_budget_extensions")
        else:
            assert rows[0]["workflow_state"] == "needs_decision"
            assert not run.artifacts.get("recovery_session")
    finally:
        await bench.close()


async def test_loading_old_timeout_snapshot_marks_tasks_for_owner_without_starting(tmp_path):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
    task = run.tasks["T01"]
    bench._set_state(run, task, "scheduled")
    bench._begin_attempt(run, task, "T01", repo=bench._ensure_run_repo(run), branch=bench._task_branch(run, "T01"))
    attempt_id = task["attempt"]["attempt_id"]
    task["tokens_used"] = run.tokens_used = 123
    run.paused = True
    run.artifacts["automation"] = {"status": "blocked", "error_type": "TimeoutError", "phase": "executing_tasks"}
    bench._persist_snapshot(run)
    await bench.close()
    restored = Workbench(bench.gateway, bench.registry, bench.data_dir, projects_root=bench.projects_root, project_auto_push=False)
    try:
        current = restored.runs[run.id]
        assert current.tasks["T01"]["state"] not in {"running", "verifying"}
        assert current.tasks["T01"]["state"] != "done"
        assert current.tasks["T01"]["needs_reconciliation"] is True
        assert current.tasks["T01"]["attempt"]["attempt_id"] == attempt_id
        assert current.tasks["T01"]["tokens_used"] == current.tokens_used == 123
        assert current.paused is True
        assert not restored.automation.tasks
        assert not restored.automation.leases
    finally:
        await restored.close()


async def test_first_timeout_confirmation_after_plan_adoption_with_attempts_already_reconciled(tmp_path, monkeypatch):
    from app.execution.baseline import hash_artifact

    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        source = dict(run.approved_baseline_hashes)
        task = run.tasks["T01"]
        attempt = {"attempt_id": "old-timeout", "status": "started", "baseline_hashes": source}
        task.update(state="needs_human", needs_reconciliation=True, paused=True, attempt=attempt, attempt_history=[copy.deepcopy(attempt)], tokens_used=123)
        run.tokens_used = 123
        run.artifacts["automation"] = {"status": "blocked", "error_type": "TimeoutError", "phase": "executing_tasks", "plan_hash": source["PLAN"]}
        await record_automation_failure(bench, run, phase="executing_tasks", error_type="TimeoutError", evidence=tmp_path / "driver.log")
        old_plan = copy.deepcopy(run.artifacts["plan"])
        new_plan = copy.deepcopy(old_plan)
        new_plan["tasks"][0]["description"] += " owner-approved correction"
        run.artifacts.update(plan=new_plan, **{"plan_1.0": old_plan}, workflow_candidates={"correction": {
            "status": "adopted", "mode": "task_revision", "changed_keys": ["PLAN"], "affected": ["T01"],
            "parent_approved_baseline_hashes": source, "hashes": {"PLAN": hash_artifact(new_plan)}, "documents": {"plan": new_plan},
        }})
        run.approved_baseline_hashes = {**source, "PLAN": hash_artifact(new_plan)}
        task["card"] = copy.deepcopy(new_plan["tasks"][0])
        await bench.resolve_reconciliation(run, "T01", "mark_obsolete_safe_retry", task["revision"], actor="owner",
            reason="核实旧中断", verified_safe_scope="task files only", risk_accepted=True)
        prior_resolutions = copy.deepcopy(task["reconciliation_resolutions"])
        async def no_execution(_run):
            return
        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            view = (await client.get(f"/api/runs/{run.id}")).json()
            assert view["reconciliation_tasks"] == []
            response = await client.post(f"/api/runs/{run.id}/automation/start", json={**body(run, gate),
                "resume_failed_tasks": True, "reconcile_obsolete_attempts": True})
        assert response.status_code == 200, response.text
        await bench.automation.tasks[run.id]
        assert task["reconciliation_resolutions"] == prior_resolutions
        assert task["attempt_history"] == [attempt] and task["tokens_used"] == run.tokens_used == 123
        detail = (await ReworkService(bench).list_for_run(run.id))["items"][0]
        assert detail["workflow_state"] == "fixing" and detail["latest_decision_id"]
        assert run.artifacts["recovery_session"]["resume_checks"][detail["problem_id"]] == ["T01"]
        assert task["state"] != "done" and not run.artifacts.get("task_budget_extensions")
    finally:
        await bench.close()


@pytest.mark.parametrize("invalid", ["pending", "broken_parent", "spec_change", "wrong_lease", "wrong_phase", "wrong_check", "permission_error"])
def test_fresh_timeout_across_plan_revision_keeps_strict_provenance_guards(invalid):
    from types import SimpleNamespace

    from app.workflow.rework.failures import _confirmed_timeout

    source = {"SPEC": "same-spec", "PLAN": "old-plan"}
    candidate = {"status": "adopted", "mode": "task_revision", "changed_keys": ["PLAN"],
        "parent_approved_baseline_hashes": dict(source), "hashes": {"PLAN": "new-plan"}}
    record = {"error_type": "TimeoutError", "phase": "executing_tasks", "plan_hash": "old-plan"}
    run = SimpleNamespace(approved_baseline_hashes={**source, "PLAN": "new-plan"},
        artifacts={"automation": record, "workflow_candidates": {"approved": candidate}})
    problem = SimpleNamespace(problem_id="P-timeout", latest_decision_id="", workflow_state="needs_decision",
        signature="automatic-session:executing_tasks:TimeoutError:old-plan", baseline_hashes=source,
        source_refs=[SimpleNamespace(kind="check", id="automation:executing_tasks")])
    assert _confirmed_timeout(problem, run, True)
    assert not _confirmed_timeout(problem, run, False)
    if invalid == "pending":
        candidate["status"] = "pending"
    elif invalid == "broken_parent":
        candidate["parent_approved_baseline_hashes"]["PLAN"] = "unrelated-plan"
    elif invalid == "spec_change":
        run.approved_baseline_hashes["SPEC"] = "another-spec"
    elif invalid == "wrong_lease":
        record["plan_hash"] = "unrelated-plan"
    elif invalid == "wrong_phase":
        record["phase"] = "acceptance"
    elif invalid == "wrong_check":
        problem.source_refs[0].id = "automation:another-phase"
    else:
        record["error_type"] = "PermissionError"
    assert not _confirmed_timeout(problem, run, True)


@pytest.mark.parametrize("task_state", ["done", "stale"])
async def test_start_allows_pending_acceptance_when_tasks_only_done_or_stale(tmp_path, monkeypatch, task_state):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        run.engine.current = "8"
        run.tasks["T01"]["state"] = task_state
        run.gates.append({
            "id": "acceptance-pending", "kind": "验收确认", "status": "pending",
            "payload": {"pass": True, "report": "pending independent browser verification"},
        })
        async def no_execution(_run):
            return
        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start", json=body(run, gate))
        assert response.status_code == 200, response.text
        await bench.automation.tasks[run.id]
        assert any(g["id"] == "acceptance-pending" and g["status"] == "pending" for g in run.gates)
    finally:
        await bench.close()


async def test_start_rejects_pending_acceptance_when_a_task_is_not_finished(tmp_path, monkeypatch):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        run.engine.current = "8"
        run.tasks["T01"]["state"] = "ready"
        run.gates.append({
            "id": "acceptance-pending", "kind": "验收确认", "status": "pending",
            "payload": {"pass": True, "report": "pending independent browser verification"},
        })
        async def must_not_drive(_run):
            raise AssertionError("pending acceptance must not start while a task is unfinished")
        monkeypatch.setattr(bench.automation, "_drive", must_not_drive)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start", json=body(run, gate))
        assert response.status_code == 409
        assert "请先处理其他待确认事项" in response.text
        assert not bench.automation.leases
    finally:
        await bench.close()
