"""Round 8: verified rejected terminal problems must not break confirmed recovery."""
from __future__ import annotations

import copy
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.execution.baseline import hash_artifact
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.schemas.docs import SpecDoc
from app.schemas.rework import (
    ArtifactRef,
    DecisionSubmit,
    ProblemCreate,
    ProblemRecord,
    ReworkDecision,
)
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.rework import failures
from app.workflow.rework.plan_repair import repair_plan_dependencies
from app.workflow.rework.repository import DecisionRepository, ProblemRepository
from app.workflow.rework.service import ReworkService
from tests.e2e.test_project_automation import body, setup
from tests.integration.test_phase6a5d_plan_timeout_recovery import PLAN_TIMEOUT_ERROR, _diagnostic
from tests.unit.test_recovery_plan_dependencies import recovery_design, recovery_graph


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


async def _make_problem_and_decision(bench, run, *, pid: str, did: str, decision: dict, evidence_path: str,
                                     problem_fields: dict | None = None, event: bool = True):
    pfields = {
        "problem_id": pid, "run_id": run.id, "project_id": run.project_id, "kind": "plan_gap",
        "workflow_state": "rejected", "title": "duplicate revision", "detail": "duplicate",
        "source_refs": [ArtifactRef(kind="task", id="CORE")],
        "baseline_hashes": dict(run.approved_baseline_hashes), "evidence_refs": [evidence_path],
        "signature": f"automatic-failure:{pid}", "latest_decision_id": did, "revision": 4,
    }
    pfields.update(problem_fields or {})
    problem = ProblemRecord(**pfields)
    df = {
        "decision_id": did, "problem_id": pid, "route": "plan_rework",
        "target_refs": [ArtifactRef(kind="task", id="CORE")],
        "actor": "owner", "actor_kind": "human", "reason": "duplicate revision rejected",
        "decision": "reject", "expected_revision": 3,
    }
    df.update(decision)
    decision_obj = ReworkDecision(**df)
    async with bench.db_session() as session:
        await ProblemRepository(session).create(problem)
        await DecisionRepository(session).add(decision_obj, run_id=run.id)
        await session.commit()
    if event:
        run.events.append({
            "seq": 900, "ts": _iso(bench.clock()), "kind": "rework.projection_reconciled",
            "subject": pid, "actor": decision_obj.actor,
            "payload": {"trigger": "problem_rejected", "actor": decision_obj.actor,
                        "basis": f"decision:{did}", "superseded_gates": []},
        })
    return problem, decision_obj


@pytest.mark.parametrize("case,expected", [
    ("valid", True),
    ("decision_approve", False),
    ("decision_bot", False),
    ("decision_no_actor", False),
    ("decision_no_reason", False),
    ("wrong_expected_revision", False),
    ("wrong_latest_decision", False),
    ("missing_evidence_file", False),
    ("missing_evidence_refs", False),
    ("missing_projection_event", False),
    ("wrong_projection_basis", False),
    ("accepted_risk_state", False),
])
async def test_verified_rejected_problem_ids_requires_real_decision_and_evidence(tmp_path, case, expected):
    bench = Workbench(Gateway(load_models(), ScriptedProvider([])), RoleRegistry(load_roles()), tmp_path)
    try:
        project = bench.create_project("reject verification")
        run = bench.create_run(project["id"], "reject verification")
        evidence = bench.run_directory(run) / "evidence" / "failures" / f"{case}.json"
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_text('{"kind":"plan_gap"}', encoding="utf-8")
        decision = {}
        problem_fields = {}
        event = True
        if case == "decision_approve":
            decision = {"decision": "approve"}
        elif case == "decision_bot":
            decision = {"actor_kind": "bot", "actor": "planner"}
        elif case == "decision_no_actor":
            decision = {"actor": ""}
        elif case == "decision_no_reason":
            decision = {"reason": " "}
        elif case == "wrong_expected_revision":
            decision = {"expected_revision": 2}
        elif case == "wrong_latest_decision":
            problem_fields = {"latest_decision_id": "different"}
        elif case == "missing_evidence_file":
            evidence.unlink()
        elif case == "missing_evidence_refs":
            problem_fields = {"evidence_refs": []}
        elif case == "missing_projection_event":
            event = False
        elif case == "wrong_projection_basis":
            event = False
        elif case == "accepted_risk_state":
            problem_fields = {"workflow_state": "accepted_risk"}
        await _make_problem_and_decision(
            bench, run, pid=f"p-{case}", did=f"d-{case}", decision=decision,
            evidence_path=str(evidence), problem_fields=problem_fields, event=event,
        )
        if case == "wrong_projection_basis":
            run.events.append({
                "seq": 901, "ts": _iso(bench.clock()), "kind": "rework.projection_reconciled",
                "subject": f"p-{case}", "actor": "owner",
                "payload": {"trigger": "problem_rejected", "actor": "owner", "basis": "decision:other"},
            })
        verified = await failures._verified_rejected_problem_ids(bench, run, {f"p-{case}"})
        assert (f"p-{case}" in verified) is expected
        if case == "accepted_risk_state":
            # accepted_risk is a legal terminal state but has no normal producer/evidence contract here.
            assert verified == frozenset()
    finally:
        await bench.close()


async def test_rejected_duplicate_after_plan_lineage_allows_confirmed_recovery(tmp_path, monkeypatch):
    bench, run, _project, _old_gate, _provider = await setup(tmp_path)
    try:
        graph, _ = repair_plan_dependencies(recovery_graph(), recovery_design())
        for card in graph.tasks:
            card.acceptance[0].cmd = ["node", "--check", card.outputs[0]]
        run.artifacts.update(
            plan=graph.model_dump(), design=recovery_design().model_dump(),
            spec=SpecDoc(features=[{
                "code": "F1", "kind": "功能", "title": "accounting",
                "acceptance": ["works"], "sources": ["S1"], "priority": "P0",
            }]).model_dump(),
        )
        for key in ("SPEC", "DESIGN", "PLAN"):
            bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
        run.gates.clear()
        gate = bench._gate(run, "PLAN基线确认", {"plan": run.artifacts["plan"]})["gate"]
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "initial plan"},
                                 actor="owner", expected_revision=run.revision)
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
            problem_id="old-timeout-rebind", run_id=run.id, project_id=run.project_id,
            kind="unknown", workflow_state="fixing", title="自动执行中断：preparing_environment",
            detail=f"LocalRunError: {PLAN_TIMEOUT_ERROR}",
            source_refs=[ArtifactRef(kind="check", id="automation:preparing_environment")],
            baseline_hashes=source, evidence_refs=[str(diagnostic)],
            signature=f"automatic-session:preparing_environment:LocalRunError:{source['PLAN']}",
            latest_decision_id="old-timeout-decision", revision=5,
        )
        async with bench.db_session() as session:
            await ProblemRepository(session).create(old_problem)
            await session.commit()
        service = ReworkService(bench)
        problem = await service.report(run.id, ProblemCreate(
            kind="plan_gap", title="CORE 任务说明缺少依赖边界",
            detail="请明确零第三方依赖与标准库测试要求", task_code="CORE",
            signature="automatic-failure:test-gap", source_refs=[{"kind": "task", "id": "CORE"}],
        ), actor="execution")
        gap_id = problem["problem"]["problem_id"]
        await service.submit_diagnosis(gap_id, {
            "candidate_kind": "plan_gap", "facts": ["任务说明未明确测试客户端依赖边界"],
            "target_candidates": [{"kind": "task", "id": "CORE"}],
        }, actor="planner")
        run.events.extend([
            {"kind": "automation.state_changed", "subject": run.id, "ts": _iso(t0),
             "payload": {"status": "preparing"}, "actor": "system"},
            {"kind": "automation.environment_agent", "subject": run.id, "ts": _iso(t0),
             "payload": {"role": "environment_planner", "workspace": f"runs/{run.id}/repo"}, "actor": "system"},
            {"kind": "automation.state_changed", "subject": run.id, "ts": _iso(t_block),
             "payload": {"status": "blocked", "error": PLAN_TIMEOUT_ERROR, "error_type": "LocalRunError",
                         "phase": "preparing_environment", "plan_hash": source["PLAN"], "task_code": ""},
             "actor": "system"},
            {"kind": "automation.state_changed", "subject": run.id, "ts": _iso(t_block + 5),
             "payload": {"status": "waiting_decision", "error": "", "plan_hash": source["PLAN"]}, "actor": "system"},
        ])
        run.artifacts["recovery_session"] = {
            "authorization_id": "prior-session", "problem_ids": [old_problem.problem_id, gap_id],
            "baseline_hashes": dict(source), "started_at": t_block, "status": "executing",
            "resume_checks": {old_problem.problem_id: ["CORE"]}, "acceptance_checkpoints": {},
        }
        run.artifacts["automation"] = {
            "status": "waiting_decision", "plan_hash": source["PLAN"], "gate_id": gate["id"],
            "execution": "trusted_local", "error": "", "services": [], "approved_at": t_block,
            "problems": [], "gates": [],
        }
        bench._persist_snapshot(run)
        preview = await service.preview(gap_id)
        old_card = copy.deepcopy(task["card"])
        patch = {
            "task_code": "CORE", "expected_card_hash": hash_artifact(old_card),
            "description": old_card["description"] + " 服务与测试仅使用 Python 标准库与 pytest。",
            "write_set": list(old_card["write_set"]),
        }
        await service.decide(gap_id, DecisionSubmit(
            decision="approve", reason="仅澄清 CORE 零第三方依赖边界",
            expected_revision=preview["problem"]["revision"],
            task_revision_patches=[patch], selected_gap_tasks=[],
        ), actor="owner", actor_kind="human")
        after_decision = await service.preview(gap_id)
        pending_gate = next(g for g in run.gates if g["id"] == after_decision["candidate"]["gate_id"])
        await bench.resolve_gate(run, pending_gate["id"], "approve", {"reason": "核对差异后批准"},
                                 actor="owner", expected_revision=run.revision)
        new_hashes = dict(run.approved_baseline_hashes)
        assert run.artifacts["recovery_session"]["baseline_hashes"] == new_hashes

        # A later duplicate task-revision problem (the C fb5 shape) reaches needs_decision.
        dup_evidence = bench.run_directory(run) / "evidence" / "failures" / "duplicate.json"
        dup_evidence.parent.mkdir(parents=True, exist_ok=True)
        dup_evidence.write_text('{"kind":"plan_gap"}', encoding="utf-8")
        dup = await service.report(run.id, ProblemCreate(
            kind="plan_gap", title="CORE duplicate revision", detail="duplicate revision request",
            task_code="CORE", signature="automatic-failure:duplicate-case",
            source_refs=[{"kind": "task", "id": "CORE"}], evidence_refs=[str(dup_evidence)],
        ), actor="execution")
        dup_id = dup["problem"]["problem_id"]
        await service.submit_diagnosis(dup_id, {
            "candidate_kind": "plan_gap", "facts": ["duplicate revision request"],
            "target_candidates": [{"kind": "task", "id": "CORE"}],
        }, actor="planner")
        dup_preview = await service.preview(dup_id)
        rejected = await service.decide(dup_id, DecisionSubmit(
            decision="reject", reason="重复修订提案无新增权限需求，拒绝", expected_revision=dup_preview["problem"]["revision"],
        ), actor="owner", actor_kind="human")
        assert rejected["problem"]["workflow_state"] == "rejected"
        # The normal rejection projection now includes the closed rejected problem.
        assert any(item["problem_id"] == dup_id and item["state"] == "rejected"
                   for item in (run.artifacts["automation"].get("problems") or []))
        assert not any(g.get("status") == "pending" for g in run.gates)

        async def no_execution(_run):
            return None

        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            accepted = await client.post(
                f"/api/runs/{run.id}/automation/start",
                json={**body(run, pending_gate), "resume_failed_tasks": True,
                      "reconcile_obsolete_attempts": True},
            )
            assert accepted.status_code == 200, accepted.text
        await bench.automation.tasks[run.id]
        session = run.artifacts["recovery_session"]
        assert old_problem.problem_id in session["problem_ids"]
        assert dup_id not in session["problem_ids"]
        assert session["baseline_hashes"] == new_hashes
        # The failed task is returned to pending/ready by legal recovery, never ignored.
        assert run.tasks["CORE"]["state"] in {"pending", "ready"}
        bench._refresh_ready(run)
        assert run.tasks["CORE"]["state"] == "ready"
    finally:
        await bench.close()


def test_rejected_projection_requires_verified_ids_and_does_not_whitelist_state(tmp_path):
    from tests.integration.test_phase6a7_old_timeout_plan_lineage import _c_final_case

    bench, run, problem, _diagnostic_path, _source, _current, _candidate, automation = _c_final_case(tmp_path)
    automation["problems"].append({"problem_id": "rejected-dup", "state": "rejected"})
    assert failures._environment_plan_timeout_evidence(bench, run, problem) is False
    assert failures._confirmed_environment_plan_timeout(bench, problem, run, True) is False
    verified = frozenset({"rejected-dup"})
    assert failures._environment_plan_timeout_evidence(
        bench, run, problem, verified_rejected_problem_ids=verified,
    ) is True
    assert failures._confirmed_environment_plan_timeout(
        bench, problem, run, True, verified_rejected_problem_ids=verified,
    ) is True
    assert failures._confirmed_environment_plan_timeout(
        bench, problem, run, False, verified_rejected_problem_ids=verified,
    ) is False
