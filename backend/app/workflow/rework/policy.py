"""Deterministic route policy and guarded problem transitions (RW-01).

Policy is intentionally boring: the domain Agent proposes a *diagnosis*, this
module decides which routes are legal and which approvals are required.  It
never guesses business meaning and never mutates state.  Confidence scores or
majority votes cannot replace the explicit conditions below.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from app.schemas.rework import (
    DiagnosisRecord,
    ImpactSet,
    ProblemKind,
    ProblemState,
    Route,
    RoutePlan,
)

POLICY_VERSION = "1"

# Candidate kind -> (stable rule id, route, owner role).
_ROUTE_RULES: dict[ProblemKind, tuple[str, Route, str]] = {
    "implementation_defect": ("R-CODE", "task_repair", "coder"),
    "design_gap": ("R-DESIGN", "design_change", "architect"),
    "design_ambiguity": ("R-DESIGN", "design_change", "architect"),
    "spec_ambiguity": ("R-SPEC", "spec_change", "product_owner"),
    "plan_gap": ("R-PLAN", "plan_rework", "planner"),
    "test_defect": ("R-TEST", "test_repair", "tester"),
    "environment_failure": ("R-ENV", "environment_retry", "operator"),
    "merge_conflict": ("R-MERGE", "merge_resolution", "integrator"),
    "dependency_wait": ("R-DEP", "wait_dependency", "planner"),
    "discussion_dispute": ("R-DISCUSSION", "discussion_revision", "moderator"),
    "unknown": ("R-TRIAGE", "manual_triage", "owner"),
}

# Event -> next state for the problem lifecycle.  ``None`` means the event is
# illegal in that state and must be rejected, never silently ignored.
PROBLEM_TRANSITIONS: dict[ProblemState, dict[str, ProblemState]] = {
    "reported": {
        "start_diagnosis": "diagnosing",
        "request_triage": "needs_triage",
        "reject": "rejected",
        "defer": "deferred",
    },
    "diagnosing": {
        "diagnosis_accepted": "planned",
        "diagnosis_inconclusive": "needs_triage",
        "decision_required": "needs_decision",
        "verification_retry": "reverifying",
        "reject": "rejected",
        "defer": "deferred",
    },
    "needs_triage": {
        "start_diagnosis": "diagnosing",
        "decision_required": "needs_decision",
        "reject": "rejected",
        "defer": "deferred",
    },
    "planned": {
        "execute_started": "fixing",
        "decision_required": "needs_decision",
        # A route with no required approvals is planned and already approved;
        # recording that human decision again is idempotent, not a new step.
        "decision_approved": "planned",
        "reject": "rejected",
        "defer": "deferred",
    },
    "needs_decision": {
        "decision_approved": "planned",
        "request_evidence": "diagnosing",
        "reject": "rejected",
        "defer": "deferred",
    },
    "fixing": {
        "verification_started": "reverifying",
        "dispatch_failed": "planned",
        "defer": "deferred",
    },
    "reverifying": {
        "verification_passed": "resolved",
        "verification_failed": "diagnosing",
        "verification_partial": "reverifying",
        "decision_required": "needs_decision",
        "defer": "deferred",
    },
    "deferred": {
        "start_diagnosis": "diagnosing",
        "reopen": "reported",
        "reject": "rejected",
    },
    "rejected": {"reopen": "reported"},
    "resolved": {"reopen": "reported"},
    "accepted_risk": {"reopen": "reported"},
}

TERMINAL_PROBLEM_STATES: frozenset[ProblemState] = frozenset({"resolved", "rejected", "accepted_risk"})

_APPROVALS: dict[Route, list[str]] = {
    "discussion_revision": ["discussion_gate"],
    "spec_change": ["change_request", "baseline_approval"],
    "design_change": ["change_request", "baseline_approval"],
    "plan_rework": ["plan_gate"],
    "task_repair": ["execution_authorization"],
    "test_repair": ["independent_confirmation"],
    "environment_retry": [],
    "merge_resolution": ["conflict_authorization"],
    "wait_dependency": [],
    "manual_triage": ["human_decision"],
}


@dataclass
class PolicyContext:
    """Facts the caller must gather from the run; policy never invents them."""

    spec_frozen: bool = False
    design_frozen: bool = False
    plan_frozen: bool = False
    authorization_valid: bool = False
    auto_repair_enabled: bool = False
    retry_budget_available: bool = True
    budget_exhausted: bool = False
    active_conflict: bool = False
    target_exists: bool = True
    same_baseline: bool = True
    independent_confirmation: bool = False
    baseline_hashes: dict[str, str] = field(default_factory=dict)
    generation: str = ""
    extra_approvals: list[str] = field(default_factory=list)


class PolicyViolation(ValueError):
    """An illegal event or route; HTTP callers map this to 422."""


def rule_for(kind: ProblemKind) -> tuple[str, Route, str]:
    return _ROUTE_RULES.get(kind, _ROUTE_RULES["unknown"])


def next_problem_state(state: str, event: str) -> ProblemState:
    transitions = PROBLEM_TRANSITIONS.get(state)  # type: ignore[arg-type]
    if transitions is None or event not in transitions:
        raise PolicyViolation(f"illegal problem transition: {state} + {event}")
    return transitions[event]


def legal_events(state: str) -> list[str]:
    return sorted(PROBLEM_TRANSITIONS.get(state, {}))  # type: ignore[arg-type]


def required_approvals(route: Route, context: PolicyContext) -> list[str]:
    approvals = list(_APPROVALS.get(route, ["human_decision"]))
    if route in {"spec_change", "design_change"}:
        frozen = context.spec_frozen if route == "spec_change" else context.design_frozen
        if frozen:
            approvals = ["change_request", "baseline_approval"]
        else:
            approvals = ["spec_gate"] if route == "spec_change" else ["design_gate"]
    if route == "task_repair" and context.authorization_valid:
        approvals = [item for item in approvals if item != "execution_authorization"]
    if route == "merge_resolution" and context.authorization_valid:
        approvals = []
    if route == "environment_retry" and not context.retry_budget_available:
        approvals = ["human_decision"]
    if route == "test_repair" and context.independent_confirmation:
        approvals = [item for item in approvals if item != "independent_confirmation"]
    for item in context.extra_approvals:
        if item not in approvals:
            approvals.append(item)
    return approvals


def _same_targets(plan: RoutePlan) -> bool:
    keys = {(ref.kind, ref.id) for ref in plan.target_refs}
    return len(keys) == 1


def route_for(diagnosis: DiagnosisRecord, context: PolicyContext | None = None) -> RoutePlan:
    """Map a validated diagnosis to the legal route.

    Evidence gaps and unknown targets are not "some route": they become
    ``manual_triage`` so the product never fabricates a repair target.
    """
    context = context or PolicyContext()
    rule_id, route, owner = rule_for(diagnosis.candidate_kind)
    hits: list[str] = [rule_id]

    if not diagnosis.evidence_complete or not diagnosis.facts:
        rule_id, route, owner = "R-TRIAGE-EVIDENCE", "manual_triage", "owner"
        hits.append("EVIDENCE_INCOMPLETE")
    elif not diagnosis.target_candidates or not context.target_exists:
        rule_id, route, owner = "R-TRIAGE-TARGET", "manual_triage", "owner"
        hits.append("TARGET_UNKNOWN")

    # An actual Git conflict is a fact, not an implementation opinion.
    if route == "task_repair" and any(
        marker in fact.lower()
        for fact in diagnosis.facts
        for marker in ("git conflict", "merge conflict", "rebase conflict", "conflict (content)")
    ):
        rule_id, route, owner = "R-MERGE", "merge_resolution", "integrator"
        hits.append("GIT_CONFLICT")

    # An application HTTP 500 is a business/implementation signal.  It is not
    # a model outage and must not be auto-retried as local environment failure.
    if route == "environment_retry" and any(
        marker in fact.lower()
        for fact in diagnosis.facts
        for marker in ("http 500", "http status 500", "application returned 500", "application error")
    ):
        rule_id, route, owner = "R-TRIAGE-APP500", "manual_triage", "owner"
        hits.append("APPLICATION_500")

    approvals = required_approvals(route, context)
    plan = RoutePlan(
        rule_id=rule_id,
        route=route,
        target_refs=list(diagnosis.target_candidates),
        owner_role=owner,
        impact=ImpactSet(target_refs=list(diagnosis.target_candidates)),
        required_approvals=approvals,
        reason="; ".join(diagnosis.violations) or "; ".join(diagnosis.facts),
        baseline_hashes=dict(context.baseline_hashes),
        policy_version=POLICY_VERSION,
        rule_hits=hits,
    )
    auto_blockers: list[str] = []
    if route not in {"task_repair", "environment_retry", "merge_resolution"}:
        auto_blockers.append("route_not_auto")
    if not _same_targets(plan):
        auto_blockers.append("target_not_unique")
    if not context.same_baseline:
        auto_blockers.append("baseline_changed")
    if context.budget_exhausted:
        auto_blockers.append("budget_exhausted")
    if context.active_conflict:
        auto_blockers.append("active_conflict")
    if route == "task_repair":
        if not context.auto_repair_enabled:
            auto_blockers.append("auto_repair_disabled")
        if not context.authorization_valid:
            auto_blockers.append("authorization_missing")
    if route == "merge_resolution" and not context.authorization_valid:
        auto_blockers.append("authorization_missing")
    if route == "environment_retry" and not context.retry_budget_available:
        auto_blockers.append("retry_exhausted")
    plan.auto_executable = not auto_blockers
    plan.rule_hits.extend(auto_blockers)
    return plan


def is_auto_executable(plan: RoutePlan) -> bool:
    return bool(plan.auto_executable) and plan.route in {
        "task_repair",
        "environment_retry",
        "merge_resolution",
    }


# --- Scheduler guards -------------------------------------------------------


@dataclass(frozen=True)
class BlockerView:
    task_code: str
    owner_kind: str
    owner_id: str
    active: bool = True
    reason: str = ""


def active_blockers(blockers: Iterable[BlockerView | Any], task_code: str) -> list[Any]:
    result = []
    for blocker in blockers:
        if isinstance(blocker, dict):
            if not blocker.get("active", True):
                continue
            if str(blocker.get("task_code") or "") not in {"", task_code}:
                continue
            result.append(blocker)
        else:
            if not blocker.active or blocker.task_code not in {"", task_code}:
                continue
            result.append(blocker)
    return result


def dispatch_allowed(
    task_code: str,
    *,
    blockers: Iterable[Any] = (),
    manual_paused: bool = False,
    problem_id: str = "",
    lane: str = "",
) -> tuple[bool, list[str]]:
    """Whether a task may be dispatched.

    A repair lane may bypass only the blocker owned by its *own* problem; human
    pauses and every other problem remain effective.  This prevents the
    "verification waits for close, close waits for verification" deadlock
    without weakening independent blockers.
    """
    reasons: list[str] = []
    if manual_paused:
        reasons.append("human_paused")
    for blocker in active_blockers(blockers, task_code):
        owner_id = str(blocker.get("owner_id") if isinstance(blocker, dict) else blocker.owner_id)
        owner_kind = str(blocker.get("owner_kind") if isinstance(blocker, dict) else blocker.owner_kind)
        if lane in {"repair", "reverify"} and problem_id and owner_kind == "problem" and owner_id == problem_id:
            continue
        reasons.append(f"{owner_kind}:{owner_id}")
    return not reasons, reasons


def stale_to_ready_guard(
    *,
    dependencies_done: bool,
    blockers: Iterable[Any] = (),
    locked: bool = False,
    budget_exhausted: bool = False,
    authorization_valid: bool = True,
    manual_paused: bool = False,
    task_code: str = "",
) -> tuple[bool, list[str]]:
    """``stale -> ready`` is legal in the table but needs this runtime guard."""
    reasons: list[str] = []
    if not dependencies_done:
        reasons.append("dependencies_not_done")
    if locked:
        reasons.append("task_locked")
    if budget_exhausted:
        reasons.append("budget_exhausted")
    if not authorization_valid:
        reasons.append("authorization_missing")
    allowed, blocked = dispatch_allowed(task_code, blockers=blockers, manual_paused=manual_paused)
    if not allowed:
        reasons.extend(blocked)
    return not reasons, reasons


def verification_is_not_skip(result: str) -> bool:
    """A pending/failed verification must never be counted as a skip."""
    return result != "skipped"


__all__ = [
    "BlockerView",
    "POLICY_VERSION",
    "PROBLEM_TRANSITIONS",
    "PolicyContext",
    "PolicyViolation",
    "TERMINAL_PROBLEM_STATES",
    "active_blockers",
    "dispatch_allowed",
    "is_auto_executable",
    "legal_events",
    "next_problem_state",
    "required_approvals",
    "route_for",
    "rule_for",
    "stale_to_ready_guard",
    "verification_is_not_skip",
]