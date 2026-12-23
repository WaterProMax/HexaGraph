"""Phase 6A.7: C-final old timeout recovers only via verified PLAN lineage + confirmation."""
from __future__ import annotations

import copy

from httpx import ASGITransport, AsyncClient

from app.execution.baseline import hash_artifact
from app.main import create_app
from app.schemas.rework import ArtifactRef, ProblemRecord
from app.workflow.rework.repository import ProblemRepository
from tests.e2e.test_project_automation import body, setup
from tests.integration.test_phase6a5d_plan_timeout_recovery import PLAN_TIMEOUT_ERROR, _diagnostic


async def test_c_final_old_timeout_requires_confirmation_and_recovers_after_plan_lineage(tmp_path, monkeypatch):
    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "reviewed"})
        source = dict(run.approved_baseline_hashes)
        old_plan = copy.deepcopy(run.artifacts["plan"])
        new_plan = copy.deepcopy(old_plan)
        new_plan["tasks"][0]["write_set"].append("tests/test_paths.py")
        new_hash = hash_artifact(new_plan)
        candidate = {
            "candidate_id": "cand-plan-c",
            "candidate_hash": "c" * 64,
            "status": "adopted",
            "mode": "task_revision",
            "changed_keys": ["PLAN"],
            "affected": ["T01"],
            "hashes": {"PLAN": new_hash},
            "parent_approved_baseline_hashes": source,
            "documents": {"plan": new_plan},
            "rework_problem_id": "old-plan-gap",
            "related_problem_ids": ["old-plan-gap"],
        }
        run.artifacts.update(
            plan=new_plan,
            **{"plan_1.0": old_plan},
            workflow_candidates={candidate["candidate_id"]: candidate},
        )
        run.approved_baseline_hashes = {**source, "PLAN": new_hash}
        task = run.tasks["T01"]
        task["card"] = copy.deepcopy(new_plan["tasks"][0])
        task.update(state="needs_human", tokens_used=0)
        gate["status"] = "approved"
        gate["payload"] = {
            **(gate.get("payload") or {}), "candidate_id": candidate["candidate_id"],
            "candidate_hash": candidate["candidate_hash"], "changed_keys": ["PLAN"],
            "problem_id": "old-plan-gap", "related_problem_ids": ["old-plan-gap"],
        }
        t_block = bench.clock()
        t0 = t_block - 600.03
        debug = bench.data_dir / "diagnostics" / f"automation-{run.id}.log"
        debug.parent.mkdir(parents=True, exist_ok=True)
        debug.write_text(_diagnostic(run.id, t_block - 0.01), encoding="utf-8")
        old_problem = ProblemRecord(
            problem_id="old-timeout-c",
            run_id=run.id,
            project_id=run.project_id,
            kind="unknown",
            workflow_state="fixing",
            title="自动执行中断：preparing_environment",
            detail=f"LocalRunError: {PLAN_TIMEOUT_ERROR}",
            source_refs=[ArtifactRef(kind="check", id="automation:preparing_environment")],
            baseline_hashes=source,
            evidence_refs=[str(debug)],
            signature=f"automatic-session:preparing_environment:LocalRunError:{source['PLAN']}",
            latest_decision_id="old-timeout-decision",
            revision=5,
        )
        async with bench.db_session() as session:
            await ProblemRepository(session).create(old_problem)
            await session.commit()
        from datetime import datetime, timezone

        def _iso(epoch: float) -> str:
            return datetime.fromtimestamp(epoch, timezone.utc).isoformat()

        run.events.extend([
            {
                "kind": "automation.state_changed",
                "subject": run.id,
                "ts": _iso(t0),
                "payload": {"status": "preparing"},
                "actor": "system",
            },
            {
                "kind": "automation.environment_agent",
                "subject": run.id,
                "ts": _iso(t0),
                "payload": {"role": "environment_planner", "workspace": f"runs/{run.id}/repo"},
                "actor": "system",
            },
            {
                "kind": "automation.state_changed",
                "subject": run.id,
                "ts": _iso(t_block),
                "payload": {
                    "status": "blocked", "error": PLAN_TIMEOUT_ERROR,
                    "error_type": "LocalRunError", "phase": "preparing_environment",
                    "plan_hash": source["PLAN"], "task_code": "",
                },
                "actor": "system",
            },
            {
                "kind": "automation.state_changed",
                "subject": run.id,
                "ts": _iso(t_block + 5),
                "payload": {"status": "waiting_decision", "error": "", "plan_hash": new_hash},
                "actor": "system",
            },
            {
                "kind": "rework.projection_reconciled",
                "subject": "old-plan-gap",
                "ts": _iso(t_block + 10),
                "payload": {
                    "trigger": "decision_approved", "actor": "owner",
                    "basis": "decision:plan-revision-owner",
                },
                "actor": "owner",
            },
        ])
        run.artifacts["recovery_session"] = {
            "authorization_id": "prior-c-session",
            "problem_ids": [old_problem.problem_id],
            "baseline_hashes": dict(run.approved_baseline_hashes),
            "started_at": t_block,
            "status": "executing",
            "resume_checks": {old_problem.problem_id: ["T01"]},
            "acceptance_checkpoints": {},
        }
        run.artifacts["automation"] = {
            "status": "waiting_decision",
            "plan_hash": new_hash,
            "gate_id": gate["id"],
            "execution": "trusted_local",
            "error": "",
            "services": [],
            "approved_at": t_block,
            "problems": [{"problem_id": old_problem.problem_id, "state": "fixing"}],
            "gates": [],
        }
        bench._persist_snapshot(run)

        async def no_execution(_run):
            return

        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Without the explicit old-interruption confirmation, strict rejection.
            refused = await client.post(
                f"/api/runs/{run.id}/automation/start",
                json={**body(run, gate), "resume_failed_tasks": True, "reconcile_obsolete_attempts": False},
            )
            assert refused.status_code == 409, refused.text
            assert "尚未处理" in refused.text
            # With explicit confirmation + verified lineage, recovery is allowed and
            # keeps the old problem in the new recovery authorization (not ignored).
            accepted = await client.post(
                f"/api/runs/{run.id}/automation/start",
                json={**body(run, gate), "resume_failed_tasks": True, "reconcile_obsolete_attempts": True},
            )
            assert accepted.status_code == 200, accepted.text
        await bench.automation.tasks[run.id]
        session = run.artifacts.get("recovery_session") or {}
        assert old_problem.problem_id in (session.get("problem_ids") or [])
        assert session.get("baseline_hashes", {}).get("PLAN") == new_hash
        assert session.get("authorization_id") != "prior-c-session"
        assert any(item.get("authorization_id") == "prior-c-session" for item in run.artifacts.get("recovery_history") or [])
        async with bench.db_session() as db:
            current = await ProblemRepository(db).get(old_problem.problem_id)
        assert current.latest_decision_id and current.latest_decision_id != "old-timeout-decision"
        assert current.workflow_state in {"fixing", "execute_started"}
    finally:
        await bench.close()
