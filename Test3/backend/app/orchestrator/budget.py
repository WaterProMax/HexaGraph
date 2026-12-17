from __future__ import annotations

from typing import Any

from app.execution.baseline import hash_artifact


def tokens_budget(points: int, tokens_per_point: int = 1_500_000) -> int:
    return points * tokens_per_point


def run_token_limit(run: Any) -> int:
    if getattr(run, "unlimited_project_tokens", False):
        return 0
    return int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)


def tokens_per_point(run: Any) -> int:
    if getattr(run, "unlimited_project_tokens", False):
        return 0
    return int((run.limits.get("orchestrator") or {}).get("tokens_per_point") or 1_500_000)


def task_budget_limits(run: Any, code: str, task: dict[str, Any]) -> tuple[int, int, int]:
    base = tokens_budget(int(task["card"].get("points") or 1), tokens_per_point(run))
    plan_hash = hash_artifact(run.artifacts.get("plan") or {})
    extra = sum(
        int(item.get("additional_tokens") or 0)
        for item in run.artifacts.get("task_budget_extensions", [])
        if item.get("task_code") == code and item.get("plan_hash") == plan_hash
    )
    return base, extra, base + extra if base else 0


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
