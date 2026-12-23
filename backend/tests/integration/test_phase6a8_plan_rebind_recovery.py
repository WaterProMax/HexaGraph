"""Phase 6A.8 D2: a PLAN-only adoption rebinds an executing recovery session.

The old timeout's evidence, problem row and manual confirmation remain required;
only the session baseline and waiting_decision automation binding move forward
through an owner-approved PLAN-only adoption chain.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone

from httpx import ASGITransport, AsyncClient

from app.execution.baseline import hash_artifact
from app.main import create_app
from app.schemas.docs import SpecDoc
from app.schemas.rework import ArtifactRef, DecisionSubmit, ProblemCreate, ProblemRecord
from app.workflow.rework.plan_repair import repair_plan_dependencies
from app.workflow.rework.repository import ProblemRepository
from app.workflow.rework.service import ReworkService
from tests.e2e.test_project_automation import body, setup
from tests.integration.test_phase6a5d_plan_timeout_recovery import PLAN_TIMEOUT_ERROR, _diagnostic
from tests.unit.test_recovery_plan_dependencies import recovery_design, recovery_graph


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


async def test_plan_only_adoption_rebinds_recovery_and_allows_confirmed_restart(tmp_path, monkeypatch):
    bench, run, _project, _old_gate, _provider = await setup(tmp_path)
    try:
        graph, _ = repair_plan_dependencies(recovery_graph(), recovery_design())
        for card in graph.tasks:
            card.acceptance[0].cmd = ["node", "--check", card.outputs[0]]
        run.artifacts.update(
            plan=graph.model_dump(),
            design=recovery_design().model_dump(),
            spec=SpecDoc(features=[{
                "code": "F1", "kind": "功能", "title": "accounting",
                "acceptance": ["works"], "sources": ["S1"], "priority": "P0",
            }]).model_dump(),
        )
        for key in ("SPEC", "DESIGN", "PLAN"):
            bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
        run.gates.clear()
        gate = bench._gate(run, "PLAN基线确认", {"plan": run.artifacts["plan"]})["gate"]
        await bench.resolve_gate(
            run, gate["id"], "approve", {"reason": "initial plan"},
            actor="owner", expected_revision=run.revision,
        )
        source = dict(run.approved_baseline_hashes)
        task = run.tasks["CORE"]
        task.update(state="needs_human", tokens_used=123)
        run.tasks["FIXTURE"].update(state="done", tokens_used=789)
        t_block = bench.clock()
        t0 = t_block - 600.03
        diagnostic = bench.data_dir / "diagnostics" / f"automation-{run.id}.log"
        diagnostic.parent.mkdir(parents=True, exist_ok=True)
        diagnostic.write_text(_diagnostic(run.id, t_block - 0.01), encoding="utf-8")
        old_problem = ProblemRecord(
            problem_id="old-timeout-rebind",
            run_id=run.id,
            project_id=run.project_id,
            kind="unknown",
            workflow_state="fixing",
            title="自动执行中断：preparing_environment",
            detail=f"LocalRunError: {PLAN_TIMEOUT_ERROR}",
            source_refs=[ArtifactRef(kind="check", id="automation:preparing_environment")],
            baseline_hashes=source,
            evidence_refs=[str(diagnostic)],
            signature=f"automatic-session:preparing_environment:LocalRunError:{source['PLAN']}",
            latest_decision_id="old-timeout-decision",
            revision=5,
        )
        async with bench.db_session() as session:
            await ProblemRepository(session).create(old_problem)
            await session.commit()

        service = ReworkService(bench)
        problem = await service.report(run.id, ProblemCreate(
            kind="plan_gap",
            title="CORE 任务说明缺少依赖边界",
            detail="请明确零第三方依赖与标准库测试要求",
            task_code="CORE",
            signature="automatic-failure:test-gap",
            source_refs=[{"kind": "task", "id": "CORE"}],
        ), actor="execution")
        gap_id = problem["problem"]["problem_id"]
        await service.submit_diagnosis(gap_id, {
            "candidate_kind": "plan_gap",
            "facts": ["任务说明未明确测试客户端依赖边界"],
            "target_candidates": [{"kind": "task", "id": "CORE"}],
        }, actor="planner")
        run.events.extend([
            {
                "kind": "automation.state_changed", "subject": run.id,
                "ts": _iso(t0), "payload": {"status": "preparing"}, "actor": "system",
            },
            {
                "kind": "automation.environment_agent", "subject": run.id,
                "ts": _iso(t0),
                "payload": {"role": "environment_planner", "workspace": f"runs/{run.id}/repo"},
                "actor": "system",
            },
            {
                "kind": "automation.state_changed", "subject": run.id,
                "ts": _iso(t_block),
                "payload": {
                    "status": "blocked", "error": PLAN_TIMEOUT_ERROR,
                    "error_type": "LocalRunError", "phase": "preparing_environment",
                    "plan_hash": source["PLAN"], "task_code": "",
                },
                "actor": "system",
            },
            {
                "kind": "automation.state_changed", "subject": run.id,
                "ts": _iso(t_block + 5),
                "payload": {"status": "waiting_decision", "error": "", "plan_hash": source["PLAN"]},
                "actor": "system",
            },
        ])
        run.artifacts["recovery_session"] = {
            "authorization_id": "prior-session",
            "problem_ids": [old_problem.problem_id, gap_id],
            "baseline_hashes": dict(source),
            "started_at": t_block,
            "status": "executing",
            "resume_checks": {old_problem.problem_id: ["CORE"]},
            "acceptance_checkpoints": {},
        }
        run.artifacts["automation"] = {
            "status": "waiting_decision",
            "plan_hash": source["PLAN"],
            "gate_id": gate["id"],
            "execution": "trusted_local",
            "error": "",
            "services": [],
            "approved_at": t_block,
            "problems": [],
            "gates": [],
        }
        bench._persist_snapshot(run)

        preview = await service.preview(gap_id)
        assert preview["plan"]["route"] == "plan_rework"
        old_card = copy.deepcopy(task["card"])
        patch = {
            "task_code": "CORE",
            "expected_card_hash": hash_artifact(old_card),
            "description": old_card["description"] + " 服务与测试仅使用 Python 标准库与 pytest。",
            "write_set": list(old_card["write_set"]),
        }
        decided = await service.decide(gap_id, DecisionSubmit(
            decision="approve",
            reason="仅澄清 CORE 零第三方依赖边界",
            expected_revision=preview["problem"]["revision"],
            task_revision_patches=[patch],
            selected_gap_tasks=[],
        ), actor="owner", actor_kind="human")
        candidate_id = decided["decision"]["candidate_id"]
        assert candidate_id
        assert run.approved_baseline_hashes == source
        after_decision = await service.preview(gap_id)
        candidate_gate_id = after_decision["candidate"]["gate_id"]
        pending_gate = next(g for g in run.gates if g["id"] == candidate_gate_id)
        resolved = await bench.resolve_gate(
            run, candidate_gate_id, "approve", {"reason": "核对差异后批准 CORE 说明修订"},
            actor="owner", expected_revision=run.revision,
        )
        assert resolved["status"] == "adopted"
        new_hashes = dict(run.approved_baseline_hashes)
        assert new_hashes["PLAN"] != source["PLAN"]
        assert {k: v for k, v in new_hashes.items() if k != "PLAN"} == {
            k: v for k, v in source.items() if k != "PLAN"
        }

        session = run.artifacts["recovery_session"]
        assert session["baseline_hashes"] == new_hashes
        assert session["authorization_id"] == "prior-session"
        assert session["status"] == "executing"
        assert session["problem_ids"] == [old_problem.problem_id, gap_id]
        assert session["resume_checks"] == {old_problem.problem_id: ["CORE"]}
        automation = run.artifacts["automation"]
        assert automation["status"] == "waiting_decision"
        assert automation["plan_hash"] == new_hashes["PLAN"]
        assert automation["gate_id"] == candidate_gate_id
        assert pending_gate["status"] == "approved"
        assert automation["gates"] == []
        assert task["state"] == "needs_human"
        assert task["tokens_used"] == 123

        async def no_execution(_run):
            return None

        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            refused = await client.post(
                f"/api/runs/{run.id}/automation/start",
                json={**body(run, pending_gate), "resume_failed_tasks": True,
                      "reconcile_obsolete_attempts": False},
            )
            assert refused.status_code == 409, refused.text
            assert "尚未处理" in refused.text
            accepted = await client.post(
                f"/api/runs/{run.id}/automation/start",
                json={**body(run, pending_gate), "resume_failed_tasks": True,
                      "reconcile_obsolete_attempts": True},
            )
            assert accepted.status_code == 200, accepted.text
        await bench.automation.tasks[run.id]
        final_session = run.artifacts["recovery_session"]
        assert old_problem.problem_id in final_session["problem_ids"]
        assert final_session["baseline_hashes"] == new_hashes
        assert final_session["authorization_id"] != "prior-session"
        assert any(item.get("authorization_id") == "prior-session"
                   for item in run.artifacts.get("recovery_history") or [])
        async with bench.db_session() as db:
            old_current = await ProblemRepository(db).get(old_problem.problem_id)
        assert old_current.workflow_state in {"fixing", "execute_started"}
        assert old_current.latest_decision_id and old_current.latest_decision_id != "old-timeout-decision"
    finally:
        await bench.close()
