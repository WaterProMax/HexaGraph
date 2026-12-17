"""A proven budget stop can resume after explicit owner confirmation and credit."""
import copy
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.workflow.rework.failures import record_automation_failure
from app.workflow.rework.service import ReworkService
from tests.e2e.test_project_automation import body, setup


@pytest.mark.parametrize("error_type,message,legacy", [
    ("LocalRunError", "环境配置已达到本次运行的模型预算", True),
    ("LocalRunError", "运行总模型预算已耗尽，已停止环境配置；请在额度管理中人工追加后重新确认恢复", False),
    ("AutomationError", "运行总模型预算已耗尽；请在额度管理中人工追加后重新确认恢复", False),
])
async def test_http_budget_interruption_needs_credit_and_ack_but_no_manual_diagnosis(tmp_path, monkeypatch, error_type, message, legacy):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        run.tokens_used = 20_250_105
        run.limits["orchestrator"]["run_token_budget"] = 20_000_000
        run.tasks["T01"].update(state="failed", tokens_used=100_000, attempt_history=[{"attempt_id": "preserve"}])
        run.artifacts["automation"] = {"status": "interrupted", "error_type": error_type, "phase": "executing_tasks"}
        log = bench.data_dir / "diagnostics" / f"automation-{run.id}.log"
        log.parent.mkdir(exist_ok=True)
        qualified = "app.workspace.local_run.LocalRunError" if error_type == "LocalRunError" else "app.workflow.automation.AutomationError"
        log.write_text(f"time=123 run={run.id} phase=executing_tasks task=\ntraceback\n{qualified}: {message}\n", encoding="utf-8")
        await record_automation_failure(bench, run, phase="executing_tasks", error_type=error_type, evidence=log)
        rows = (await ReworkService(bench).list_for_run(run.id))["items"]
        if legacy:
            # This is the pre-fix problem, whose evidence points to the original
            # diagnostic file, not the new immutable budget record.
            from app.workflow.rework.repository import ProblemRepository
            async with bench.db_session() as session:
                await ProblemRepository(session).update_fields(rows[0]["problem_id"], evidence_refs=[str(log)])
                await session.commit()
        else:
            log.write_text("an unrelated later failure", encoding="utf-8")
        history = copy.deepcopy(run.tasks["T01"]["attempt_history"])
        async def no_execution(_run):
            return
        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            url = f"/api/runs/{run.id}/automation/start"
            payload = {**body(run, gate), "resume_failed_tasks": True, "reconcile_obsolete_attempts": True}
            insufficient = await client.post(url, json=payload)
            assert insufficient.status_code == 409 and "总预算" in insufficient.text
            run.limits["orchestrator"]["run_token_budget"] = 23_000_000
            unconfirmed = await client.post(url, json={**payload, "reconcile_obsolete_attempts": False})
            assert unconfirmed.status_code == 409 and rows[0]["problem_id"] in unconfirmed.text
            response = await client.post(url, json={**payload, "expected_revision": run.revision})
            assert response.status_code == 200, response.text
        await bench.automation.tasks[run.id]
        detail = await ReworkService(bench).get(rows[0]["problem_id"])
        assert detail["problem"]["workflow_state"] == "fixing"
        assert "运行总预算中断" in detail["decisions"][-1]["reason"]
        assert run.artifacts["recovery_session"]["resume_checks"][rows[0]["problem_id"]] == ["T01"]
        # A later batch finishes normally, clearing the controller exception.
        # The next owner-confirmed PLAN revision must retain the old budget
        # approval without relying on that latest error_type field or log.
        from app.execution.baseline import hash_artifact
        from app.schemas.rework import ProblemRecord
        from app.workflow.rework.failures import _confirmed_budget

        source = dict(run.approved_baseline_hashes)
        old_plan = copy.deepcopy(run.artifacts["plan"])
        new_plan = copy.deepcopy(old_plan)
        new_plan["tasks"][0]["description"] += " owner-reviewed correction"
        run.artifacts.update(plan=new_plan, **{"plan_1.0": old_plan}, workflow_candidates={"next": {
            "status": "adopted", "mode": "task_revision", "changed_keys": ["PLAN"], "affected": ["T01"],
            "parent_approved_baseline_hashes": source, "hashes": {"PLAN": hash_artifact(new_plan)}, "documents": {"plan": new_plan}}})
        run.approved_baseline_hashes = {**source, "PLAN": hash_artifact(new_plan)}
        run.tasks["T01"]["card"] = copy.deepcopy(new_plan["tasks"][0])
        run.tasks["T01"]["state"] = "needs_human"
        run.artifacts["automation"] = {"status": "waiting_decision", "plan_hash": source["PLAN"]}
        log.write_text("later unrelated controller output", encoding="utf-8")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            repeated = await client.post(url, json={**body(run, gate), "resume_failed_tasks": True, "reconcile_obsolete_attempts": False})
        assert repeated.status_code == 200, repeated.text
        await bench.automation.tasks[run.id]
        detail = await ReworkService(bench).get(rows[0]["problem_id"])
        prior_problem = ProblemRecord.model_validate(detail["problem"])
        assert _confirmed_budget(bench, prior_problem, run, False)
        assert run.tokens_used == 20_250_105 and run.tasks["T01"]["attempt_history"] == history
        assert len(detail["decisions"]) == 2 and detail["problem"]["workflow_state"] == "fixing"
        if legacy:
            valid_session = copy.deepcopy(run.artifacts["recovery_session"])
            run.artifacts["recovery_session"]["resume_checks"] = {}
            assert not _confirmed_budget(bench, prior_problem, run, False)
            run.artifacts["recovery_session"] = valid_session
            old_limit = run.limits["orchestrator"]["run_token_budget"]
            run.limits["orchestrator"]["run_token_budget"] = run.tokens_used
            assert not _confirmed_budget(bench, prior_problem, run, False)
            run.limits["orchestrator"]["run_token_budget"] = old_limit
            frozen = next(Path(uri) for uri in prior_problem.evidence_refs if Path(uri).name.startswith("automation-budget-"))
            original_content = frozen.read_text(encoding="utf-8")
            frozen.write_text(original_content + "tampered", encoding="utf-8")
            assert not _confirmed_budget(bench, prior_problem, run, False)
            frozen.write_text(original_content, encoding="utf-8")
        assert run.tasks["T01"]["state"] != "done"
        assert run.tasks["T01"]["attempt_history"] == history
        assert run.tokens_used == 20_250_105
        if legacy:
            from app.schemas.rework import ProblemRecord
            from app.workflow.rework.failures import _confirmed_budget
            log.write_text("a subsequent unrelated failure", encoding="utf-8")
            assert _confirmed_budget(bench, ProblemRecord.model_validate(detail["problem"]), run, True)
    finally:
        await bench.close()


async def test_other_local_run_error_cannot_borrow_budget_approval(tmp_path, monkeypatch):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        run.artifacts["automation"] = {"status": "interrupted", "error_type": "LocalRunError", "phase": "executing_tasks"}
        log = bench.data_dir / "diagnostics" / f"automation-{run.id}.log"
        log.parent.mkdir(exist_ok=True)
        log.write_text(f"run={run.id} phase=executing_tasks task=\napp.workspace.local_run.LocalRunError: dependency installation failed\n", encoding="utf-8")
        await record_automation_failure(bench, run, phase="executing_tasks", error_type="LocalRunError", evidence=log)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start", json={**body(run, gate), "resume_failed_tasks": True, "reconcile_obsolete_attempts": True})
        assert response.status_code == 409 and "不会自动忽略未知问题" in response.text
        assert not bench.automation.tasks and not run.artifacts.get("recovery_session")
    finally:
        await bench.close()
