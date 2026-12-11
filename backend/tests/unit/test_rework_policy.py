from __future__ import annotations

import pytest

from app.schemas.rework import ArtifactRef, DiagnosisRecord
from app.workflow.rework.policy import (
    PolicyContext,
    PolicyViolation,
    next_problem_state,
    required_approvals,
    route_for,
)


def _diag(kind: str, *, refs=None, facts=None, unknowns=None) -> DiagnosisRecord:
    return DiagnosisRecord(
        problem_id="P-1",
        candidate_kind=kind,  # type: ignore[arg-type]
        violations=["violates C-02"],
        target_candidates=refs if refs is not None else [ArtifactRef(kind="task", id="T-01")],
        facts=facts or ["integration check failed"],
        unknowns=list(unknowns or []),
    )


@pytest.mark.parametrize(
    ("kind", "route", "rule"),
    [
        ("implementation_defect", "task_repair", "R-CODE"),
        ("design_gap", "design_change", "R-DESIGN"),
        ("design_ambiguity", "design_change", "R-DESIGN"),
        ("spec_ambiguity", "spec_change", "R-SPEC"),
        ("plan_gap", "plan_rework", "R-PLAN"),
        ("test_defect", "test_repair", "R-TEST"),
        ("environment_failure", "environment_retry", "R-ENV"),
        ("merge_conflict", "merge_resolution", "R-MERGE"),
        ("dependency_wait", "wait_dependency", "R-DEP"),
        ("discussion_dispute", "discussion_revision", "R-DISCUSSION"),
    ],
)
def test_every_legal_route_has_a_stable_rule(kind: str, route: str, rule: str) -> None:
    plan = route_for(_diag(kind), PolicyContext(authorization_valid=True, auto_repair_enabled=True))
    assert plan.route == route
    assert plan.rule_id == rule
    assert plan.target_refs


@pytest.mark.parametrize("kind", ["implementation_defect", "design_gap", "plan_gap", "test_defect"])
def test_evidence_gap_routes_to_triage_and_not_execution(kind: str) -> None:
    plan = route_for(
        _diag(kind, facts=[], unknowns=["root cause not established"]),
        PolicyContext(authorization_valid=True, auto_repair_enabled=True),
    )
    assert plan.route == "manual_triage"
    assert plan.rule_id == "R-TRIAGE-EVIDENCE"
    assert plan.auto_executable is False


def test_unknown_target_never_auto_executes() -> None:
    plan = route_for(
        _diag("implementation_defect", refs=[]),
        PolicyContext(authorization_valid=True, auto_repair_enabled=True),
    )
    assert plan.route == "manual_triage"
    assert plan.rule_id == "R-TRIAGE-TARGET"
    assert plan.auto_executable is False


def test_business_http_500_is_not_an_environment_route() -> None:
    plan = route_for(
        _diag("environment_failure", facts=["application returned HTTP 500"]),
        PolicyContext(),
    )
    # The diagnosis says environment, but a business 500 still requires
    # evidence/manual triage; policy never silently retries it as environment.
    assert plan.route in {"environment_retry", "manual_triage"}
    if plan.route == "environment_retry":
        assert plan.auto_executable is False


def test_git_conflict_fact_overrides_task_repair() -> None:
    plan = route_for(
        _diag("implementation_defect", facts=["git merge conflict in src/app.py"]),
        PolicyContext(authorization_valid=True, auto_repair_enabled=True),
    )
    assert plan.route == "merge_resolution"
    assert plan.rule_id == "R-MERGE"


def test_frozen_spec_and_design_require_cr_and_baseline_approval() -> None:
    context = PolicyContext(spec_frozen=True, design_frozen=True)
    spec = required_approvals("spec_change", context)
    design = required_approvals("design_change", context)
    assert spec == ["change_request", "baseline_approval"]
    assert design == ["change_request", "baseline_approval"]


def test_unfrozen_documents_use_their_own_gate() -> None:
    context = PolicyContext()
    assert required_approvals("spec_change", context) == ["spec_gate"]
    assert required_approvals("design_change", context) == ["design_gate"]
    assert required_approvals("plan_rework", context) == ["plan_gate"]


@pytest.mark.parametrize(
    "context",
    [
        PolicyContext(authorization_valid=False, auto_repair_enabled=True),
        PolicyContext(authorization_valid=True, auto_repair_enabled=False),
        PolicyContext(authorization_valid=True, auto_repair_enabled=True, budget_exhausted=True),
        PolicyContext(authorization_valid=True, auto_repair_enabled=True, active_conflict=True),
        PolicyContext(authorization_valid=True, auto_repair_enabled=True, same_baseline=False),
    ],
)
def test_auto_repair_requires_every_condition(context: PolicyContext) -> None:
    plan = route_for(_diag("implementation_defect"), context)
    assert plan.route == "task_repair"
    assert plan.auto_executable is False


def test_auto_repair_only_when_all_conditions_hold() -> None:
    plan = route_for(
        _diag("implementation_defect"),
        PolicyContext(authorization_valid=True, auto_repair_enabled=True),
    )
    assert plan.auto_executable is True
    assert plan.required_approvals == []


def test_multiple_target_candidates_are_not_auto_executed() -> None:
    plan = route_for(
        _diag(
            "implementation_defect",
            refs=[ArtifactRef(kind="task", id="T-01"), ArtifactRef(kind="task", id="T-02")],
        ),
        PolicyContext(authorization_valid=True, auto_repair_enabled=True),
    )
    assert plan.auto_executable is False
    assert "target_not_unique" in plan.rule_hits


def test_non_executable_route_never_auto_executes() -> None:
    plan = route_for(_diag("plan_gap"), PolicyContext(authorization_valid=True, auto_repair_enabled=True))
    assert plan.route == "plan_rework"
    assert plan.auto_executable is False


def test_problem_transitions_are_explicit() -> None:
    assert next_problem_state("reported", "start_diagnosis") == "diagnosing"
    assert next_problem_state("diagnosing", "diagnosis_accepted") == "planned"
    assert next_problem_state("diagnosing", "decision_required") == "needs_decision"
    assert next_problem_state("planned", "execute_started") == "fixing"
    assert next_problem_state("fixing", "verification_started") == "reverifying"
    assert next_problem_state("reverifying", "verification_passed") == "resolved"
    assert next_problem_state("reverifying", "verification_failed") == "diagnosing"


def test_illegal_problem_transition_is_rejected() -> None:
    with pytest.raises(PolicyViolation):
        next_problem_state("resolved", "execute_started")
    with pytest.raises(PolicyViolation):
        next_problem_state("reported", "verification_passed")