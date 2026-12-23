from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def tokens_budget(points: int, tokens_per_point: int = 1_500_000) -> int:
    return points * tokens_per_point


@dataclass(frozen=True)
class TaskBudgetPolicy:
    """Authoritative task budget policy.

    Historical runs keep their points-based policy.  A single-task execution
    authorization may additionally set an explicit cumulative cap; approved
    plan extensions still affect the historical policy, but can never lift
    that explicit cap.
    """

    task_code: str
    points: int
    tokens_per_point: int
    base_limit: int
    approved_extra: int
    policy_limit: int
    authorization_limit: int | None
    effective_limit: int
    used: int
    remaining: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_code": self.task_code,
            "base_limit": self.base_limit,
            "approved_extra": self.approved_extra,
            "policy_limit": self.policy_limit,
            "authorization_limit": self.authorization_limit,
            "effective_limit": self.effective_limit,
            "used": self.used,
            "remaining": self.remaining,
        }


def task_budget_policy(
    run: Any,
    task: dict[str, Any],
    *,
    authorization_limit: int | None = None,
) -> TaskBudgetPolicy:
    if authorization_limit is not None:
        if isinstance(authorization_limit, bool) or not isinstance(authorization_limit, int) or authorization_limit <= 0:
            raise ValueError("single-task authorization budget limit must be a positive integer")
    card = task.get("card") or {}
    points = int(card.get("points") or 0)
    orchestrator = (getattr(run, "limits", None) or {}).get("orchestrator") or {}
    tokens_per_point = int(orchestrator.get("tokens_per_point") or 1_500_000)
    base_limit = tokens_budget(points, tokens_per_point)
    artifacts = getattr(run, "artifacts", None) or {}
    from app.execution.baseline import hash_artifact

    current_plan_hash = hash_artifact(artifacts.get("plan") or {})
    code = str(task.get("code") or "")
    approved_extra = 0
    for approval in artifacts.get("task_budget_extensions", []):
        if approval.get("plan_hash") == current_plan_hash and approval.get("task_code") == code:
            approved_extra += int(approval.get("additional_tokens") or 0)
    policy_limit = base_limit + approved_extra
    effective_limit = min(policy_limit, authorization_limit) if authorization_limit is not None else policy_limit
    used = int(task.get("tokens_used") or 0)
    return TaskBudgetPolicy(
        task_code=code,
        points=points,
        tokens_per_point=tokens_per_point,
        base_limit=base_limit,
        approved_extra=approved_extra,
        policy_limit=policy_limit,
        authorization_limit=authorization_limit,
        effective_limit=effective_limit,
        used=used,
        remaining=max(effective_limit - used, 0),
    )


def check_budget(
    used: int,
    limit: int,
    *,
    warn_ratio: float = 0.8,
) -> dict[str, Any]:
    if limit <= 0:
        return {"ok": True, "warn": False, "exceeded": False, "ratio": 0.0}
    ratio = used / limit
    return {
        "ok": used < limit,
        "warn": ratio >= warn_ratio,
        "exceeded": used >= limit,
        "ratio": ratio,
    }
