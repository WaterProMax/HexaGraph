"""Human, plan-bound budget changes. Approval never authorizes execution."""
from __future__ import annotations

import copy
from typing import Any

from app.execution.baseline import hash_artifact


def approve_budget(bench: Any, run: Any, body: Any) -> dict:
    bench._reject_retired(run)
    payload = body.model_dump()
    for previous in run.artifacts.get("budget_approvals", []):
        if previous["request_id"] == body.request_id:
            if previous["request"] != payload:
                raise ValueError("此审批编号已用于其他内容，请刷新后重新确认")
            return previous
    if run.status in {"done", "terminated"}:
        raise ValueError("此运行已结束，不能追加执行额度")
    worker = bench.automation.tasks.get(run.id)
    if (worker and not worker.done()) or any(t.get("state") in {"running", "verifying"} for t in run.tasks.values()):
        raise ValueError("请先停止自动执行，等待正在执行的任务结束后再追加额度")
    if run.revision != body.expected_revision or hash_artifact(run.artifacts.get("plan") or {}) != body.plan_hash:
        raise ValueError("运行或计划已改变，请刷新后重新核对额度")
    orch = run.limits.get("orchestrator") or {}
    old_limit = int(orch.get("run_token_budget") or 0)
    if body.expected_run_limit != old_limit:
        raise ValueError("运行总额度已改变，请刷新后重新核对")
    additions = {code: amount for code, amount in body.additional_task_tokens.items() if amount}
    if not body.additional_run_tokens and not additions:
        raise ValueError("请填写至少一项正整数追加额度")
    if not old_limit:
        if body.additional_run_tokens:
            raise ValueError("此运行未设置总额度上限，无需追加运行总额度")
        new_limit = 0
    else:
        new_limit = old_limit + body.additional_run_tokens
        if new_limit <= run.tokens_used or sum(additions.values()) > new_limit - run.tokens_used:
            raise ValueError("追加后的运行总额度不足，请同时增加运行总额度；历史消耗不会清零")
    task_changes = []
    for code, amount in additions.items():
        task = run.tasks.get(code)
        if not task or task.get("state") in {"done", "cancelled", "skipped"}:
            raise ValueError(f"{code} 不是可追加额度的未完成任务")
        current = bench.task_token_limit(run, task)
        if current + amount <= int(task.get("tokens_used") or 0):
            raise ValueError(f"{code} 追加后仍无可用额度，请核对消耗与上限")
        from app.workflow.budget.service import TaskBudgetService

        budget = TaskBudgetService(bench)
        base = budget.base_limit(run, task)
        ceiling = int(base * float(budget.rules(run)["max_original_strategy_ratio"]))
        if base and current + amount > ceiling:
            raise ValueError(f"{code} 的任务额度追加超过原策略上限，不能绕过预算策略；原消耗保留")
        task_changes.append({"task_code": code, "before": current, "additional_tokens": amount, "after": current + amount})
    record = {"request_id": body.request_id, "request": payload, "actor": "owner", "actor_kind": "human",
              "reason": body.reason.strip() or "人工确认追加额度", "plan_hash": body.plan_hash, "approved_at": bench.clock(),
              "used": run.tokens_used, "before": old_limit, "additional_run_tokens": body.additional_run_tokens,
              "after": new_limit, "tasks": task_changes, "executed": False}
    backup, old_revision = copy.deepcopy(run.artifacts), run.revision
    old_limits = copy.deepcopy(run.limits)
    try:
        run.limits.setdefault("orchestrator", {})["run_token_budget"] = new_limit
        for code, amount in additions.items():
            run.artifacts.setdefault("task_budget_extensions", []).append({
                "task_code": code, "additional_tokens": amount, "plan_hash": body.plan_hash,
                "actor": "owner", "approved_at": record["approved_at"], "budget_approval_id": body.request_id,
                "decision_id": f"owner:{body.request_id}:{code}:{amount}",
            })
        run.artifacts.setdefault("budget_approvals", []).append(record)
        run.revision += 1
        bench._persist_snapshot(run)
    except Exception:
        run.artifacts.clear()
        run.artifacts.update(backup)
        run.limits.clear()
        run.limits.update(old_limits)
        run.revision = old_revision
        raise
    bench.emit(run, "budget.approved", "", {k: v for k, v in record.items() if k != "request"}, "owner")
    if body.additional_run_tokens:
        bench.emit(run, "budget.run_increased", "", {
            "before": old_limit, "after": new_limit, "additional_tokens": body.additional_run_tokens, "used": run.tokens_used,
        }, "owner")
    return record
