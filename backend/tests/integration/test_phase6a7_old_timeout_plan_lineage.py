"""Phase 6A.7: confirmed old timeout survives a PLAN-only revision (C final shape)."""
from __future__ import annotations

import pytest

from app.workflow.rework import failures
from tests.integration.test_phase6a5d_plan_timeout_recovery import _snapshot_case


def _c_final_case(tmp_path):
    bench, run, problem, diagnostic, source, new_hash, gate, candidate, automation, events = _snapshot_case(tmp_path)
    current = {"DESIGN": source["DESIGN"], "PLAN": new_hash}
    # C final: the already-confirmed timeout is listed in the recovery session
    # under the newly adopted PLAN, the automation snapshot has since been
    # overwritten by a new waiting_decision session (no reconciled dict) and
    # now only lists the new planned problem.
    run.artifacts["recovery_session"] = {
        "authorization_id": "auth-c-final",
        "problem_ids": [problem.problem_id, "problem-gap-6a5d"],
        "baseline_hashes": dict(current),
        "resume_checks": {problem.problem_id: ["T1"], "problem-gap-6a5d": ["T1"]},
        "acceptance_checkpoints": {},
    }
    automation.update(
        status="waiting_decision",
        plan_hash=new_hash,
        problems=[{"problem_id": "new-problem-c-final", "state": "planned"}],
        gates=[],
    )
    automation.pop("reconciled", None)
    gap_event = next(event for event in run.events if event["kind"] == "rework.projection_reconciled")
    gap_event["subject"] = "problem-gap-6a5d"
    run.events = [
        *events,
        {"seq": 7, "ts": "2026-12-22T15:08:27+00:00", "kind": "automation.state_changed",
         "subject": run.id, "actor": "system",
         "payload": {"status": "waiting_decision",
                     "problems": [{"problem_id": "new-problem-c-final", "state": "planned"}], "gates": []}},
    ]
    return bench, run, problem, diagnostic, source, current, candidate, automation


def test_c_final_confirmed_timeout_is_corroborated_after_plan_adoption(tmp_path):
    bench, run, problem, _diagnostic, _source, _current, _candidate, _automation = _c_final_case(tmp_path)
    assert failures._environment_plan_timeout_evidence(bench, run, problem) is True
    assert failures._confirmed_environment_plan_timeout(bench, problem, run, True) is True
    assert failures._confirmed_environment_plan_timeout(bench, problem, run, False) is False


@pytest.mark.parametrize("case,expected", [
    ("missing_resume_checks", False),
    ("missing_previous_membership", False),
    ("missing_projection_event", False),
    ("broken_plan_lineage", False),
    ("newer_blocked_event", False),
    ("automation_wrong_plan", False),
    ("additional_unresolved_problem", False),
    ("other_session_fixing_problem", True),
    ("new_fixing_problem", False),
    ("latest_execution_present", False),
])
def test_c_final_timeout_path_rejects_unverified_or_widened_states(tmp_path, case, expected):
    bench, run, problem, _diagnostic, source, current, candidate, automation = _c_final_case(tmp_path)
    if case == "missing_resume_checks":
        run.artifacts["recovery_session"]["resume_checks"] = {}
    elif case == "missing_previous_membership":
        run.artifacts["recovery_session"]["problem_ids"] = ["problem-gap-6a5d"]
    elif case == "missing_projection_event":
        run.events = [event for event in run.events if event["kind"] != "rework.projection_reconciled"]
    elif case == "broken_plan_lineage":
        candidate["parent_approved_baseline_hashes"] = {**source, "PLAN": "f" * 64}
    elif case == "newer_blocked_event":
        run.events.append({
            "seq": 8, "ts": "2026-12-22T15:10:00+00:00", "kind": "automation.state_changed",
            "subject": run.id, "actor": "system",
            "payload": {"status": "blocked", "error": "另一个阻塞", "error_type": "LocalRunError",
                        "phase": "preparing_environment", "task_code": ""},
        })
    elif case == "automation_wrong_plan":
        automation["plan_hash"] = "0" * 64
    elif case == "additional_unresolved_problem":
        automation["problems"].append({"problem_id": "other-blocker", "state": "needs_decision"})
    elif case == "other_session_fixing_problem":
        automation["problems"].append({"problem_id": "problem-gap-6a5d", "state": "fixing"})
    elif case == "new_fixing_problem":
        automation["problems"].append({"problem_id": "other-blocker", "state": "fixing"})
    elif case == "latest_execution_present":
        problem.latest_execution_id = "exec-later"
    evidence = failures._environment_plan_timeout_evidence(bench, run, problem)
    assert evidence is expected
    assert failures._confirmed_environment_plan_timeout(bench, problem, run, True) is expected
    assert failures._confirmed_environment_plan_timeout(bench, problem, run, False) is False
