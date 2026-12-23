"""One execution-authorization decision for every execution entry point.

This is **not** a second grant store.  It calls the existing admission helpers
and reads the existing run profile / evidence dimensions, then tells the caller
whether the requested action may proceed.  Scope, baseline freshness, DAG and
tool checks stay in their existing implementations (``_granted_scope`` etc.).

Policy (enforced by tests):

* spec approval is not execution authorization; PLAN must be approved too;
* a ``legacy`` run is denied unless the host injected a test executor or the
  explicit, local-only automation driver holds a current plan-bound lease;
* ``granted_v1`` real execution also needs the server-owned safety gate;
* scripted/replay runs are a *simulated* exception with honest evidence labels.
"""

from __future__ import annotations

import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from app.execution.run_profile import (
    PROFILE_CONFLICT,
    PROFILE_GRANTED,
    PROFILE_LEGACY,
    PROFILE_UNSPECIFIED,
    run_execution_profile,
)
from app.workflow.admission import WorkflowRejected, assert_phase_admission
from app.workflow.evidence import evidence_for_run


@dataclass(frozen=True)
class ExecutionDecision:
    allowed: bool
    error_category: str = ""
    detail: str = ""
    status_code: int = 409
    blocked_reason: str = ""
    simulated: bool = False
    model_mode: str = "not_run"
    execution_mode: str = "not_run"
    evidence_level: str = "not_run"


def is_simulated(bench: Any) -> bool:
    """Side-effect-free executor injected by the host (never by provider type)."""
    return getattr(bench, "simulated_executor", None) is not None


def local_execution_test_authorized(bench: Any) -> bool:
    policy = getattr(bench, "execution_policy", None)
    return bool(getattr(policy, "local_execution_authorized", False))


# Only set inside a controlled, problem-scoped reverify request.  It is never
# restored from disk/request input and cannot authorize unrelated scheduling.
_SCOPED_REVERIFY: ContextVar[dict[str, str] | None] = ContextVar(
    "scoped_reverify_authorization", default=None
)


def activate_scoped_reverify(authorization_id: str, run_id: str, problem_id: str):
    return _SCOPED_REVERIFY.set({
        "authorization_id": authorization_id,
        "run_id": run_id,
        "problem_id": problem_id,
    })


def reset_scoped_reverify(token: Any) -> None:
    _SCOPED_REVERIFY.reset(token)


def scoped_reverify_allowed(
    run: Any,
    *,
    action: str,
    task_codes: set[str] | None = None,
    problem_id: str = "",
) -> bool:
    """Validate a persisted, short-lived, problem-scoped human authorization."""
    context = _SCOPED_REVERIFY.get()
    if not context or context.get("run_id") != getattr(run, "id", ""):
        return False
    if action not in {"execute", "reverify"}:
        return False
    if problem_id and problem_id != context.get("problem_id"):
        return False
    records = ((getattr(run, "artifacts", None) or {}).get("reverify_authorizations") or {})
    record = records.get(context.get("authorization_id") or "") if isinstance(records, dict) else None
    if not isinstance(record, dict):
        return False
    if record.get("status") != "active":
        return False
    if record.get("authorization_id") != context.get("authorization_id"):
        return False
    if record.get("run_id") != getattr(run, "id", "") or record.get("project_id") != getattr(run, "project_id", ""):
        return False
    if record.get("problem_id") != context.get("problem_id"):
        return False
    try:
        expires_at = float(record.get("expires_at") or 0)
    except (TypeError, ValueError):
        return False
    if expires_at <= time.time():
        return False
    if record.get("profile") != "legacy":
        return False
    from app.execution.baseline import hash_artifact
    from app.execution.run_profile import run_approved_baseline_hashes

    if record.get("plan_hash") != hash_artifact((getattr(run, "artifacts", None) or {}).get("plan") or {}):
        return False
    if record.get("baseline_hashes") != dict(run_approved_baseline_hashes(run)):
        return False
    if task_codes is not None:
        allowed = set(record.get("task_codes") or [])
        if not set(task_codes) <= allowed:
            return False
    return True


# A single-task execution authorization is activated only inside the
# controller while one exact task attempt runs.  It is never restored from a
# snapshot/request and can never authorize scheduling or another task.
_SINGLE_TASK_EXECUTION: ContextVar[dict[str, str] | None] = ContextVar(
    "single_task_execution_authorization", default=None
)


def activate_single_task_execution(
    authorization_id: str, run_id: str, problem_id: str, operator: str
):
    return _SINGLE_TASK_EXECUTION.set({
        "authorization_id": authorization_id,
        "run_id": run_id,
        "problem_id": problem_id,
        "operator": operator,
    })


def reset_single_task_execution(token: Any) -> None:
    _SINGLE_TASK_EXECUTION.reset(token)


def current_single_task_authorization(run: Any, task_code: str | None = None) -> dict[str, Any] | None:
    """Return the active, still-valid single-task grant record, if any."""
    context = _SINGLE_TASK_EXECUTION.get()
    if not context or context.get("run_id") != getattr(run, "id", ""):
        return None
    records = ((getattr(run, "artifacts", None) or {}).get("single_task_execution_authorizations") or {})
    record = records.get(context.get("authorization_id") or "") if isinstance(records, dict) else None
    if not isinstance(record, dict):
        return None
    if record.get("status") != "active":
        return None
    if record.get("authorization_id") != context.get("authorization_id"):
        return None
    if record.get("operator") != context.get("operator"):
        return None
    if record.get("run_id") != getattr(run, "id", "") or record.get("project_id") != getattr(run, "project_id", ""):
        return None
    if getattr(run, "status", "") == "terminated" or getattr(run, "paused", False):
        return None
    if record.get("problem_id") != context.get("problem_id"):
        return None
    if task_code is not None and record.get("task_code") != task_code:
        return None
    try:
        expires_at = float(record.get("expires_at") or 0)
    except (TypeError, ValueError, AttributeError):
        return None
    if expires_at <= time.time():
        return None
    if record.get("profile") != "legacy":
        return None
    from app.execution.baseline import hash_artifact
    from app.execution.run_profile import run_approved_baseline_hashes

    if record.get("plan_hash") != hash_artifact((getattr(run, "artifacts", None) or {}).get("plan") or {}):
        return None
    if record.get("baseline_hashes") != dict(run_approved_baseline_hashes(run)):
        return None
    return record


def single_task_execution_allowed(
    run: Any,
    *,
    action: str,
    task_codes: set[str] | None = None,
) -> bool:
    if action != "execute" or not task_codes:
        return False
    record = current_single_task_authorization(run)
    if record is None:
        return False
    return set(task_codes) == {str(record.get("task_code") or "")}


def active_single_task_budget_limit(run: Any, task_code: str) -> int | None:
    record = current_single_task_authorization(run, task_code)
    if record is None:
        return None
    try:
        limit = int(record.get("task_budget_limit") or 0)
    except (TypeError, ValueError):
        return None
    return limit if limit > 0 else None


def single_task_execution_active(run: Any, task_code: str) -> bool:
    return current_single_task_authorization(run, task_code) is not None


def decide_execution(
    bench: Any,
    run: Any,
    action: str,
    *,
    task_codes: set[str] | None = None,
    discussion: Any | None = None,
) -> ExecutionDecision:
    evidence = evidence_for_run(bench, run)
    simulated = is_simulated(bench)
    from app.workflow.invalidation import baseline_drift

    drift = baseline_drift(run)
    if drift:
        return ExecutionDecision(
            allowed=False,
            error_category="baseline_stale",
            detail=f"approved baseline changed: {', '.join(drift)}; re-approval required",
            status_code=409,
            blocked_reason="baseline_stale",
            simulated=simulated,
            model_mode=evidence["model_mode"],
            execution_mode=evidence["execution_mode"],
            evidence_level=evidence["level"],
        )
    try:
        assert_phase_admission(action, discussion=discussion, run=run)
    except WorkflowRejected as exc:
        return ExecutionDecision(
            allowed=False,
            error_category=exc.category,
            detail=exc.message,
            status_code=exc.status_code,
            blocked_reason=exc.blocked_reason,
            simulated=simulated,
            model_mode=evidence["model_mode"],
            execution_mode=evidence["execution_mode"],
            evidence_level=evidence["level"],
        )

    profile = run_execution_profile(run)
    from app.workflow.invalidation import baseline_provenance

    provenance = baseline_provenance(run)
    if provenance == "unknown":
        return ExecutionDecision(
            allowed=False,
            error_category="baseline_unverifiable",
            detail="run has baseline hashes but no verifiable human approval; explicit re-approval required",
            status_code=409,
            blocked_reason="baseline_unverifiable",
            simulated=simulated,
            model_mode=evidence["model_mode"],
            execution_mode=evidence["execution_mode"],
            evidence_level=evidence["level"],
        )
    base = dict(
        simulated=simulated,
        model_mode=evidence["model_mode"],
        execution_mode=evidence["execution_mode"],
        evidence_level=evidence["level"],
    )
    if profile in (PROFILE_UNSPECIFIED, PROFILE_CONFLICT):
        category = "profile_conflict" if profile == PROFILE_CONFLICT else "profile_unspecified"
        return ExecutionDecision(
            allowed=False,
            error_category=category,
            detail="run execution profile is not usable",
            status_code=409,
            blocked_reason=category,
            **base,
        )
    if profile == PROFILE_GRANTED:
        if not simulated and not bool(getattr(bench, "execution_safety_ready", False)):
            return ExecutionDecision(
                allowed=False,
                error_category="execution_safety_not_ready",
                detail="granted execution isolation and authorization are not ready",
                status_code=409,
                blocked_reason="execution_safety_not_ready",
                **base,
            )
        return ExecutionDecision(allowed=True, **base)
    if profile == PROFILE_LEGACY:
        automation = getattr(bench, "automation", None)
        if simulated or local_execution_test_authorized(bench) or (
            automation is not None and automation.authorized(run)
        ) or scoped_reverify_allowed(run, action=action, task_codes=task_codes) or single_task_execution_allowed(
            run, action=action, task_codes=task_codes
        ):
            return ExecutionDecision(allowed=True, **base)
        return ExecutionDecision(
            allowed=False,
            error_category="profile_not_granted_v1",
            detail=(
                "real execution requires granted_v1, an active grant, matching baselines "
                "and the server-owned safety gate; scripted model output alone does not "
                "authorize workspace writes, commands or merges"
            ),
            status_code=403,
            blocked_reason="profile_not_granted_v1",
            **base,
        )
    return ExecutionDecision(
        allowed=False,
        error_category="profile_unspecified",
        detail="run execution profile is not usable",
        status_code=409,
        blocked_reason="profile_unspecified",
        **base,
    )


__all__ = [
    "ExecutionDecision",
    "decide_execution",
    "is_simulated",
    "activate_single_task_execution",
    "reset_single_task_execution",
    "current_single_task_authorization",
    "single_task_execution_allowed",
    "active_single_task_budget_limit",
    "single_task_execution_active",
]
