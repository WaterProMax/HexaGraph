"""Phase 6A.5d: recover an already-confirmed historical plan timeout after a PLAN-only approval."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.execution.baseline import hash_artifact
from app.workflow.rework import failures

PLAN_TIMEOUT_ERROR = "环境配置超过十分钟时限，已停止"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _diagnostic(run_id: str, timestamp: float) -> str:
    return (
        f"time={timestamp:.6f} run={run_id} phase=preparing_environment task=\n"
        "Traceback (most recent call last):\n"
        '  File "/app/workflow/automation.py", line 381, in _drive\n'
        "    await bench.prepare_automation_environment(run, repo, initial=True)\n"
        '  File "/app/services/runtime.py", line 7755, in prepare_automation_environment\n'
        "    await prepare(self, run, root, initial=initial)\n"
        '  File "/app/workspace/execution_environment.py", line 384, in prepare\n'
        '    raise LocalRunError("环境配置超过十分钟时限，已停止") from None\n'
        f"app.workspace.local_run.LocalRunError: {PLAN_TIMEOUT_ERROR}\n"
    )


def _snapshot_case(tmp_path: Path, monkeypatch=None):
    old_plan = {"tasks": [{"code": "T1", "description": "old", "write_set": ["a.py"]}], "capacity": 20}
    new_plan = {"tasks": [{"code": "T1", "description": "new", "write_set": ["a.py", "tests/test_a.py"]}], "capacity": 20}
    old_hash, new_hash = hash_artifact(old_plan), hash_artifact(new_plan)
    source = {"DESIGN": "d" * 64, "PLAN": old_hash}
    current = {**source, "PLAN": new_hash}
    run_id, project_id = "run-6a5d", "project-6a5d"
    timeout_problem = "problem-timeout-6a5d"
    gap_problem = "problem-gap-6a5d"
    candidate = {
        "candidate_id": "candidate-plan-6a5d",
        "candidate_hash": "c" * 64,
        "mode": "task_revision",
        "status": "adopted",
        "changed_keys": ["PLAN"],
        "hashes": {"PLAN": new_hash},
        "parent_approved_baseline_hashes": source,
        "documents": {"plan": new_plan},
        "affected": ["T1"],
        "rework_problem_id": gap_problem,
        "related_problem_ids": [gap_problem],
    }
    gate = {
        "id": "gate-plan-6a5d",
        "kind": "PLAN基线确认",
        "status": "approved",
        "payload": {
            "candidate_id": candidate["candidate_id"],
            "candidate_hash": candidate["candidate_hash"],
            "changed_keys": ["PLAN"],
            "problem_id": gap_problem,
            "related_problem_ids": [gap_problem],
        },
    }
    t0 = 1_797_940_000.0
    t_block = t0 + 600.03
    automation = {
        "status": "waiting_decision",
        "plan_hash": old_hash,
        "gate_id": "gate-old-plan",
        "execution": "trusted_local",
        "error": "",
        "services": [],
        "approved_at": t0,
        "problems": [
            {"problem_id": timeout_problem, "state": "fixing"},
            {"problem_id": gap_problem, "state": "planned"},
        ],
        "gates": [],
        "reconciled": {
            "trigger": "decision_approved",
            "actor": "owner",
            "basis": "decision:decision-gap-6a5d",
            "at": _iso(t_block + 30),
        },
    }
    events = [
        {"seq": 1, "ts": _iso(t0), "kind": "automation.state_changed", "subject": run_id,
         "payload": {"status": "preparing"}, "actor": "system"},
        {"seq": 2, "ts": _iso(t0), "kind": "automation.environment_agent", "subject": run_id,
         "payload": {"role": "environment_planner", "workspace": f"runs/{run_id}/repo"}, "actor": "system"},
        {"seq": 3, "ts": _iso(t_block), "kind": "automation.state_changed", "subject": run_id,
         "payload": {"status": "blocked", "error": PLAN_TIMEOUT_ERROR, "error_type": "LocalRunError",
                     "phase": "preparing_environment", "task_code": ""}, "actor": "system"},
        {"seq": 4, "ts": _iso(t_block + 10), "kind": "automation.state_changed", "subject": run_id,
         "payload": {"status": "waiting_decision",
                     "problems": [{"problem_id": gap_problem, "state": "needs_decision"}],
                     "gates": ["gate-gap-6a5d"]}, "actor": "system"},
        {"seq": 5, "ts": _iso(t_block + 20), "kind": "gate.created", "subject": gate["id"],
         "payload": {"kind": "PLAN基线确认"}, "actor": "system"},
        {"seq": 6, "ts": _iso(t_block + 25), "kind": "rework.projection_reconciled", "subject": gap_problem,
         "payload": {"trigger": "decision_approved", "actor": "owner",
                     "basis": "decision:decision-gap-6a5d", "superseded_gates": []}, "actor": "owner"},
    ]
    diagnostic_path = tmp_path / "diagnostics" / f"automation-{run_id}.log"
    diagnostic_path.parent.mkdir(parents=True, exist_ok=True)
    diagnostic_path.write_text(_diagnostic(run_id, t_block - 0.01), encoding="utf-8")
    problem = SimpleNamespace(
        problem_id=timeout_problem, kind="unknown", workflow_state="fixing",
        latest_decision_id="decision-timeout-6a5d", latest_execution_id="",
        signature=f"automatic-session:preparing_environment:LocalRunError:{old_hash}",
        baseline_hashes=dict(source),
        source_refs=[SimpleNamespace(kind="check", id="automation:preparing_environment")],
        evidence_refs=[str(diagnostic_path)],
    )
    run = SimpleNamespace(
        id=run_id, project_id=project_id, approved_baseline_hashes=dict(current),
        limits={"orchestrator": {"run_token_budget": 6_000_000}}, tokens_used=123,
        provenance={"mode": "local"}, gates=[gate],
        tasks={"T1": {"state": "needs_human"}},
        artifacts={
            "plan": new_plan, "plan_old": old_plan,
            "workflow_candidates": {candidate["candidate_id"]: candidate},
            "automation": automation,
            "recovery_session": {
                "authorization_id": "auth-6a5d", "problem_ids": [timeout_problem],
                "baseline_hashes": dict(source),
                "resume_checks": {timeout_problem: ["T1"]},
                "acceptance_checkpoints": {},
            },
            "recovery_history": [],
        },
        events=events,
    )
    bench = SimpleNamespace(data_dir=tmp_path, run_directory=lambda _run: tmp_path)
    return bench, run, problem, diagnostic_path, source, new_hash, gate, candidate, automation, events


@pytest.mark.parametrize("case,expected", [
    ("waiting_decision_approved", True),
    ("blocked_current", True),
    ("waiting_decision_without_reconciled", False),
    ("waiting_decision_without_projection_event", False),
    ("waiting_decision_projection_before_block", False),
    ("waiting_decision_without_waiting_event", False),
    ("waiting_decision_extra_blocker", False),
    ("waiting_decision_automation_error", False),
    ("waiting_decision_wrong_plan_hash", False),
    ("waiting_decision_unapproved_gate", False),
    ("waiting_decision_unadopted_candidate", False),
    ("waiting_decision_broken_chain", False),
    ("waiting_decision_non_plan_change", False),
    ("other_baseline_changed", False),
    ("latest_execution_present", False),
    ("no_previous_confirmation", False),
    ("cross_run_diagnostic", False),
    ("forged_diagnostic", False),
    ("newer_other_blocked_event", False),
])
def test_confirmed_plan_timeout_accepts_only_explained_plan_only_waiting_decision(tmp_path, case, expected):
    bench, run, problem, diagnostic, source, new_hash, gate, candidate, automation, events = _snapshot_case(tmp_path)
    if case == "blocked_current":
        automation.update(status="blocked", error=PLAN_TIMEOUT_ERROR, error_type="LocalRunError",
                          phase="preparing_environment", plan_hash=source["PLAN"], task_code="")
        run.events = [event for event in events if event["payload"].get("status") not in {"waiting_decision"}]
        run.events = [event for event in run.events if event["kind"] != "rework.projection_reconciled"]
    elif case == "waiting_decision_without_reconciled":
        automation.pop("reconciled")
    elif case == "waiting_decision_without_projection_event":
        run.events = [event for event in events if event["kind"] != "rework.projection_reconciled"]
    elif case == "waiting_decision_projection_before_block":
        projection = next(event for event in events if event["kind"] == "rework.projection_reconciled")
        run.events = [projection, *[event for event in events if event is not projection]]
    elif case == "waiting_decision_without_waiting_event":
        run.events = [event for event in events if event["payload"].get("status") != "waiting_decision"]
    elif case == "waiting_decision_extra_blocker":
        automation["problems"].append({"problem_id": "other-blocker", "state": "needs_decision"})
    elif case == "waiting_decision_automation_error":
        automation["error"] = "另一个阻塞"
    elif case == "waiting_decision_wrong_plan_hash":
        automation["plan_hash"] = new_hash
    elif case == "waiting_decision_unapproved_gate":
        gate["status"] = "pending"
    elif case == "waiting_decision_unadopted_candidate":
        candidate["status"] = "pending"
    elif case == "waiting_decision_broken_chain":
        candidate["parent_approved_baseline_hashes"] = {**source, "PLAN": "f" * 64}
    elif case == "waiting_decision_non_plan_change":
        candidate["changed_keys"] = ["PLAN", "DESIGN"]
    elif case == "other_baseline_changed":
        run.approved_baseline_hashes["DESIGN"] = "x" * 64
    elif case == "latest_execution_present":
        problem.latest_execution_id = "exec-6a5d"
    elif case == "no_previous_confirmation":
        run.artifacts.pop("recovery_session")
    elif case == "cross_run_diagnostic":
        diagnostic.write_text(_diagnostic("other-run", 1_797_940_000.0 + 600.03 - 0.01), encoding="utf-8")
    elif case == "forged_diagnostic":
        text = diagnostic.read_text(encoding="utf-8").replace(
            f"app.workspace.local_run.LocalRunError: {PLAN_TIMEOUT_ERROR}",
            "app.workspace.local_run.LocalRunError: 已通过",
        )
        diagnostic.write_text(text, encoding="utf-8")
    elif case == "newer_other_blocked_event":
        run.events.append({
            "seq": 7, "ts": _iso(1_797_940_000.0 + 600.03 + 40),
            "kind": "automation.state_changed", "subject": run.id,
            "payload": {"status": "blocked", "error": "另一个阻塞", "error_type": "LocalRunError",
                        "phase": "preparing_environment", "task_code": ""}, "actor": "system",
        })
    assert failures._environment_plan_timeout_evidence(bench, run, problem) is expected
    assert failures._confirmed_environment_plan_timeout(bench, problem, run, True) is expected
    assert failures._confirmed_environment_plan_timeout(bench, problem, run, False) is False
