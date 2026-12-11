"""Read-only rework projection for API, monitor and graph (RW-10).

Nothing here writes or triggers work.  Problem state, task state and automation
session state stay separate fields; a projection never turns ``stale`` into
``skipped`` or a pending verification into a pass.
"""

from __future__ import annotations

from typing import Any, Iterable

from app.schemas.rework import (
    ProblemRecord,
    ReworkDecision,
    ReworkExecution,
    TaskBlocker,
    VerificationRecord,
)

_CLOSED = {"resolved", "rejected", "accepted_risk"}


def counts(problems: Iterable[ProblemRecord]) -> dict[str, int]:
    result: dict[str, int] = {}
    for problem in problems:
        result[problem.workflow_state] = result.get(problem.workflow_state, 0) + 1
    return result


def active_problems(problems: Iterable[ProblemRecord]) -> list[ProblemRecord]:
    return [item for item in problems if item.workflow_state not in _CLOSED]


def problem_detail(
    problem: ProblemRecord,
    *,
    decisions: Iterable[ReworkDecision] = (),
    executions: Iterable[ReworkExecution] = (),
    verifications: Iterable[VerificationRecord] = (),
    blockers: Iterable[TaskBlocker] = (),
) -> dict[str, Any]:
    """Fixed detail order: symptom -> evidence/rule -> target/role -> impact
    -> completion/recovery -> attempts and events."""
    latest_decision = list(decisions)[-1] if list(decisions) else None
    latest_verification = list(verifications)[-1] if list(verifications) else None
    plan = problem.route_plan or {}
    return {
        "symptom": {
            "problem_id": problem.problem_id,
            "kind": problem.kind,
            "severity": problem.severity,
            "detail": problem.detail,
            "state": problem.workflow_state,
        },
        "evidence_and_rule": {
            "evidence_refs": list(problem.evidence_refs),
            "source_refs": [ref.model_dump(mode="json") for ref in problem.source_refs],
            "rule_id": plan.get("rule_id", ""),
            "reason": plan.get("reason", ""),
            "policy_version": plan.get("policy_version", ""),
        },
        "target": {
            "target_refs": [ref.model_dump(mode="json") for ref in (latest_decision.target_refs if latest_decision else problem.source_refs)],
            "owner_role": plan.get("owner_role", ""),
            "required_approvals": plan.get("required_approvals", []),
        },
        "impact": plan.get("impact", {}),
        "completion": {
            "resume_checks": plan.get("resume_checks", []),
            "latest_verification": latest_verification.model_dump(mode="json") if latest_verification else None,
            "blockers": [item.model_dump(mode="json") for item in blockers],
        },
        "attempts": [item.model_dump(mode="json") for item in executions],
        "decision": latest_decision.model_dump(mode="json") if latest_decision else None,
        "revision": problem.revision,
    }


def monitor_projection(
    *,
    problems: Iterable[ProblemRecord],
    blockers: Iterable[TaskBlocker],
    task_states: dict[str, str],
    attempt_purposes: dict[str, str] | None = None,
    projection_pending: bool = False,
) -> dict[str, Any]:
    items = list(problems)
    active = active_problems(items)
    return {
        "problems": {
            "active": len(active),
            "counts": counts(items),
            "items": [
                {
                    "problem_id": item.problem_id,
                    "state": item.workflow_state,
                    "kind": item.kind,
                    "revision": item.revision,
                    "task_code": item.task_code,
                }
                for item in active
            ],
        },
        "blockers": [item.model_dump(mode="json") for item in blockers if item.active],
        "task_states": dict(task_states),
        "attempt_purposes": dict(attempt_purposes or {}),
        "projection_pending": projection_pending,
        "validity": {
            "has_blockers": any(item.active for item in blockers),
            "has_active_problem": bool(active),
        },
    }


def feedback_edges(
    problems: Iterable[ProblemRecord],
    *,
    active_only: bool = True,
) -> list[dict[str, Any]]:
    """Stable feedback edges for the graph.

    The id is derived from problem/ref identity (not an array index), and these
    edges are kept out of the execution DAG by the frontend.
    """
    edges: list[dict[str, Any]] = []
    for problem in problems:
        if active_only and problem.workflow_state in _CLOSED:
            continue
        plan = problem.route_plan or {}
        targets = plan.get("target_refs") or [
            ref.model_dump(mode="json") for ref in problem.source_refs
        ]
        if not targets:
            continue
        for target in targets:
            source = problem.source_refs[0].model_dump(mode="json") if problem.source_refs else {
                "kind": "problem",
                "id": problem.problem_id,
            }
            edges.append(
                {
                    "id": f"feedback:{problem.problem_id}:{target.get('kind')}:{target.get('id')}",
                    "problem_id": problem.problem_id,
                    "source_ref": source,
                    "target_ref": target,
                    "state": problem.workflow_state,
                    "label": problem.title or problem.detail[:40],
                }
            )
    return edges


__all__ = [
    "active_problems",
    "counts",
    "feedback_edges",
    "monitor_projection",
    "problem_detail",
]