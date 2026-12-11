from __future__ import annotations

from app.schemas.rework import ArtifactRef, DiagnosisRecord, ProblemRecord, VerificationRecord
from app.workflow.rework.service import ReworkService


def _problem(execution: str = "E-2") -> ProblemRecord:
    return ProblemRecord(
        problem_id="P-1",
        run_id="R-1",
        source_refs=[ArtifactRef(kind="task", id="T-01")],
        latest_execution_id=execution,
    )


def _diagnosis() -> DiagnosisRecord:
    return DiagnosisRecord(
        problem_id="P-1",
        candidate_kind="implementation_defect",
        target_candidates=[ArtifactRef(kind="task", id="T-01")],
        facts=["x"],
    )


def _record(rework_id: str, result: str = "passed") -> VerificationRecord:
    return VerificationRecord(
        problem_id="P-1",
        rework_id=rework_id,
        check_id="T-01:acceptance",
        task_code="T-01",
        result=result,  # type: ignore[arg-type]
    )


def test_old_execution_evidence_cannot_close_current_round() -> None:
    service = ReworkService(None)  # pure coverage helper
    groups = service._coverage_groups(_problem("E-2"), _diagnosis(), [_record("E-1")])
    assert groups == {"target": False, "source": False}


def test_current_execution_evidence_closes_both_groups_when_source_equals_target() -> None:
    service = ReworkService(None)
    groups = service._coverage_groups(_problem("E-2"), _diagnosis(), [_record("E-2")])
    assert groups == {"target": True, "source": True}


def test_failed_or_skipped_current_evidence_does_not_count() -> None:
    service = ReworkService(None)
    groups = service._coverage_groups(
        _problem("E-2"), _diagnosis(), [_record("E-2", "failed"), _record("E-2", "skipped")]
    )
    assert groups == {"target": False, "source": False}


def test_target_check_does_not_satisfy_a_different_source_task() -> None:
    service = ReworkService(None)
    problem = _problem("E-1")
    problem.source_refs = [ArtifactRef(kind="task", id="T-02")]
    diagnosis = DiagnosisRecord(
        problem_id="P-1",
        candidate_kind="implementation_defect",
        target_candidates=[ArtifactRef(kind="task", id="T-01")],
        facts=["x"],
    )
    record = VerificationRecord(
        problem_id="P-1",
        rework_id="E-1",
        check_id="T-01:acceptance",
        task_code="T-01",
        result="passed",
    )
    groups = service._coverage_groups(problem, diagnosis, [record])
    assert groups == {"target": True, "source": False}


def test_unbound_old_evidence_cannot_close_current_round() -> None:
    service = ReworkService(None)
    problem = _problem("E-2")
    record = VerificationRecord(
        problem_id="P-1", rework_id="", check_id="T-01:acceptance", task_code="T-01", result="passed"
    )
    assert service._coverage_groups(problem, _diagnosis(), [record]) == {"target": False, "source": False}
