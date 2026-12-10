from __future__ import annotations

import pytest

from app.schemas.rework import ArtifactRef, DiagnosisRecord, ProblemRecord
from app.workflow.rework.diagnosis import (
    DiagnosisInvalid,
    RunFacts,
    build_diagnosis_context,
    classify_failure_signal,
    parse_diagnosis,
    repeated_signature,
    signature_for,
    validate_diagnosis,
)


def _facts() -> RunFacts:
    return RunFacts(
        run_id="R-1",
        task_codes={"T-01", "T-02"},
        spec_items={"F1"},
        design_items={"iface:api"},
        plan_tasks={"T-01", "T-02"},
        checks={"T-01:0"},
        files={"src/app.py"},
        baseline_hashes={"SPEC": "s1", "PLAN": "p1"},
    )


def _problem() -> ProblemRecord:
    return ProblemRecord(problem_id="P-1", run_id="R-1", detail="接口不一致")


def test_valid_diagnosis_points_at_current_run_facts() -> None:
    diagnosis = parse_diagnosis(
        {
            "candidate_kind": "implementation_defect",
            "violations": ["C-02"],
            "target_candidates": [{"kind": "task", "id": "T-01"}],
            "facts": ["实现返回字段与 C-02 不一致"],
        },
        problem=_problem(),
        facts=_facts(),
    )
    assert diagnosis.target_candidates[0].id == "T-01"
    assert diagnosis.evidence_complete


def test_model_cannot_invent_a_task_target() -> None:
    with pytest.raises(DiagnosisInvalid):
        parse_diagnosis(
            {
                "candidate_kind": "implementation_defect",
                "target_candidates": [{"kind": "task", "id": "T-99"}],
                "facts": ["invented"],
            },
            problem=_problem(),
            facts=_facts(),
        )


def test_model_cannot_invent_spec_or_design_items() -> None:
    with pytest.raises(DiagnosisInvalid):
        parse_diagnosis(
            {
                "candidate_kind": "spec_ambiguity",
                "target_candidates": [{"kind": "SPEC", "id": "F99"}],
                "facts": ["ambiguous"],
            },
            problem=_problem(),
            facts=_facts(),
        )
    with pytest.raises(DiagnosisInvalid):
        parse_diagnosis(
            {
                "candidate_kind": "design_gap",
                "target_candidates": [{"kind": "DESIGN", "id": "iface:ghost"}],
                "facts": ["missing interface"],
            },
            problem=_problem(),
            facts=_facts(),
        )


def test_diagnosis_without_facts_is_incomplete() -> None:
    diagnosis = DiagnosisRecord(
        problem_id="P-1", candidate_kind="implementation_defect",
        target_candidates=[ArtifactRef(kind="task", id="T-01")],
    )
    assert validate_diagnosis(diagnosis, _facts()) == ["diagnosis.facts must not be empty"]


def test_implementation_diagnosis_requires_task_target() -> None:
    diagnosis = DiagnosisRecord(
        problem_id="P-1",
        candidate_kind="implementation_defect",
        target_candidates=[ArtifactRef(kind="SPEC", id="F1")],
        facts=["x"],
    )
    assert any("task target" in item for item in validate_diagnosis(diagnosis, _facts()))


def test_taxonomy_separates_rate_limit_and_application_500() -> None:
    rate = classify_failure_signal(text="429 too many requests", status_code=429, source="model")
    app500 = classify_failure_signal(text="API returned 500", status_code=500, source="app")
    assert rate["category"] == "model_rate_limit"
    assert rate["retryable"] is True
    assert app500["category"] == "application_http_500"
    assert app500["is_environment"] is False
    assert app500["retryable"] is False


def test_taxonomy_detects_git_conflict_and_dependency_wait() -> None:
    conflict = classify_failure_signal(text="CONFLICT (content): Merge conflict in src/app.py")
    wait = classify_failure_signal(text="waiting on upstream task T-02")
    assert conflict["category"] == "git_conflict"
    assert wait["category"] == "dependency_wait"


def test_repeated_signature_escalates_without_proving_plan_wrong() -> None:
    signature = signature_for(category="implementation_mismatch", check_id="T-01:0", detail="same")
    repeated, count = repeated_signature([signature, signature, signature], limit=3)
    assert repeated is True
    assert count == 3
    repeated, count = repeated_signature([signature, "other"], limit=3)
    assert repeated is False


def test_context_is_allowlisted_and_contains_no_secret_blob() -> None:
    context = build_diagnosis_context(
        _problem(),
        _facts(),
        task_cards={"T-01": {"code": "T-01", "title": "x"}},
        allowed_files={"src/app.py"},
    )
    assert context["allowed_files"] == ["src/app.py"]
    assert context["known_targets"]["tasks"] == ["T-01", "T-02"]
    assert "secrets" not in context
    assert "env" not in context


def test_diagnosis_is_bound_to_problem_run() -> None:
    with pytest.raises(DiagnosisInvalid):
        parse_diagnosis(
            {"candidate_kind": "implementation_defect", "target_candidates": [{"kind": "task", "id": "T-01"}]},
            problem=_problem(),
            facts=_facts(),
        )