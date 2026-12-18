"""Read-only checks shared by recovery and individual attempt reconciliation."""
from __future__ import annotations

from typing import Any

from app.execution.run_profile import run_approved_baseline_hashes
from app.orchestrator.states import can_transition


def retry_state_issue(code: str, state: str) -> str | None:
    # blocked keeps its owners; closing an attempt does not release the task.
    if state in {"failed", "needs_human", "blocked"} or can_transition(state, "reconcile_failed"):
        return None
    return f"{code} 当前为 {state}，不能核实为可重试；请在任务详情处理状态（task_state_not_acceptable）"


def preflight_retry_reconciliation(bench: Any, run: Any) -> list[str]:
    """Check every pending task before closing the first interrupted attempt.

    This does not replace revision, risk, authorization or budget checks at
    commit time. It never mutates tasks, releases blockers or invokes models.
    """
    from app.workflow.plan_lineage import approved_plan_path, verify_preserved_completion

    issues = []
    baselines = dict(run_approved_baseline_hashes(run))
    for code, task in run.tasks.items():
        if not task.get("needs_reconciliation"):
            continue
        attempts = bench._unresolved_attempts(run, code, task)
        if not attempts:
            issues.append(f"{code} 标记为待核实，但没有可核实的尝试记录；请在任务详情检查中断历史")
            continue
        state_issue = retry_state_issue(code, str(task.get("state") or ""))
        if state_issue:
            issues.append(state_issue)
        for attempt in attempts:
            if not attempt.get("attempt_id"):
                issues.append(f"{code} 的旧尝试缺少编号；请先核对中断历史")
                continue
            source = dict(attempt.get("baseline_hashes") or {})
            if source != baselines and not approved_plan_path(run, source, code=code):
                issues.append(f"{code} 的旧尝试 {attempt['attempt_id']} 缺少连续已批准计划；请先核对修订审批历史")
        current = task.get("attempt") or {}
        if task.get("state") == "done" and current.get("status") == "finished_ok" and any(
            attempt.get("attempt_id") != current.get("attempt_id") for attempt in attempts
        ):
            proof = verify_preserved_completion(run, task, expected_repo=bench.run_directory(run) / "repo")
            if not proof.ok:
                issues.append(f"{code} 的已有完成结果缺少有效证明（{proof.reason}）；请先复核完成证据，不能直接复用")
    return list(dict.fromkeys(issues))
