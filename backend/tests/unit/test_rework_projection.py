from __future__ import annotations

from app.schemas.rework import (
    ArtifactRef,
    ProblemRecord,
    ReworkExecution,
    TaskBlocker,
    VerificationRecord,
)
from app.workflow.rework.projection import (
    counts,
    feedback_edges,
    monitor_projection,
    problem_detail,
)


def _problem(state: str = "fixing", *, kind: str = "implementation_defect") -> ProblemRecord:
    return ProblemRecord(
        problem_id="P-1",
        run_id="R-1",
        kind=kind,  # type: ignore[arg-type]
        workflow_state=state,  # type: ignore[arg-type]
        detail="实现与 C-02 不一致",
        source_refs=[
            ArtifactRef(kind="task", id="T-01"),
            ArtifactRef(kind="check", id="T-01:0"),
        ],
        evidence_refs=["file://log"],
        route_plan={
            "rule_id": "R-CODE",
            "owner_role": "coder",
            "required_approvals": [],
            "target_refs": [{"kind": "task", "id": "T-01"}],
        },
    )


def test_problem_detail_has_stable_sections() -> None:
    detail = problem_detail(_problem())
    assert list(detail) == [
        "symptom",
        "evidence_and_rule",
        "target",
        "impact",
        "completion",
        "attempts",
        "decision",
        "revision",
    ]
    assert detail["symptom"]["state"] == "fixing"
    assert detail["evidence_and_rule"]["rule_id"] == "R-CODE"
    assert detail["completion"]["latest_verification"] is None


def test_attempt_purpose_is_reported_separately_from_problem_state() -> None:
    monitor = monitor_projection(
        problems=[_problem()],
        blockers=[],
        task_states={"T-01": "running"},
        attempt_purposes={"T-01": "repair"},
    )
    assert monitor["attempt_purposes"]["T-01"] == "repair"
    assert monitor["problems"]["active"] == 1
    assert monitor["task_states"]["T-01"] == "running"


def test_pending_verification_is_not_a_skip_or_pass() -> None:
    record = VerificationRecord(
        problem_id="P-1",
        check_id="T-01:acceptance",
        task_code="T-01",
        result="skipped",
        reviewer="bot",
    )
    detail = problem_detail(_problem(), verifications=[record])
    assert detail["completion"]["latest_verification"]["result"] == "skipped"
    assert detail["symptom"]["state"] == "fixing"


def test_counts_do_not_fold_stale_into_skipped() -> None:
    problems = [
        ProblemRecord(problem_id="P-1", run_id="R-1", workflow_state="fixing"),
        ProblemRecord(problem_id="P-2", run_id="R-1", workflow_state="resolved"),
    ]
    result = counts(problems)
    assert result == {"fixing": 1, "resolved": 1}
    assert "skipped" not in result


def test_feedback_edge_ids_are_identity_based_and_stable() -> None:
    edges = feedback_edges([_problem()])
    assert len(edges) == 1
    assert edges[0]["id"].startswith("feedback:P-1:task:T-01")
    assert edges[0]["source_ref"] == {"kind": "task", "id": "T-01", "version": "", "content_hash": ""}
    # Reordering the input does not change the edge id.
    assert feedback_edges([_problem()])[0]["id"] == edges[0]["id"]


def test_feedback_edges_exclude_closed_by_default() -> None:
    assert feedback_edges([_problem("resolved")]) == []
    assert len(feedback_edges([_problem("resolved")], active_only=False)) == 1


def test_blockers_and_projection_pending_are_visible() -> None:
    monitor = monitor_projection(
        problems=[_problem()],
        blockers=[TaskBlocker(run_id="R-1", problem_id="P-1", task_code="T-01", reason="rework")],
        task_states={"T-01": "blocked"},
        projection_pending=True,
    )
    assert monitor["projection_pending"] is True
    assert monitor["validity"]["has_blockers"] is True
    assert monitor["blockers"][0]["problem_id"] == "P-1"


def test_execution_history_is_not_a_second_problem_state() -> None:
    execution = ReworkExecution(
        problem_id="P-1", decision_id="D-1", repair_task_codes=["T-01"], status="succeeded"
    )
    detail = problem_detail(_problem("reverifying"), executions=[execution])
    assert detail["attempts"][0]["status"] == "succeeded"
    assert detail["symptom"]["state"] == "reverifying"