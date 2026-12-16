"""The only task-budget decision function. Callers must not reimplement these thresholds."""
from __future__ import annotations

from dataclasses import dataclass

from app.workflow.budget.allocation import extension_room
from app.workflow.budget.progress import ProgressEvidence, classify_progress

POLICY_VERSION = "task-budget-v1"

DEFAULT_POLICY = {
    "mode": "adaptive",
    "warning_ratio": 0.8,
    "evaluation_ratio": 1.0,
    "auto_extension_ratio": 0.25,
    "mandatory_review_ratio": 1.5,
    "max_original_strategy_ratio": 2.0,
    "max_auto_extensions": 4,
    "sibling_reserve_tokens": 100_000,
    "call_reserve_tokens": 20_000,
}

CONTINUE = "CONTINUE"
WARN = "WARN"
AUTO_EXTEND = "AUTO_EXTEND"
REASSESS = "REASSESS"
WAIT_FOR_BUDGET = "WAIT_FOR_BUDGET"
REWORK_REQUIRED = "REWORK_REQUIRED"
HUMAN_DECISION_REQUIRED = "HUMAN_DECISION_REQUIRED"
STOP_ORIGINAL_STRATEGY = "STOP_ORIGINAL_STRATEGY"

_BLOCKING = {
    REASSESS,
    WAIT_FOR_BUDGET,
    REWORK_REQUIRED,
    HUMAN_DECISION_REQUIRED,
    STOP_ORIGINAL_STRATEGY,
}


@dataclass(frozen=True)
class BudgetContext:
    run_id: str
    task_code: str
    task_revision: int
    plan_hash: str
    task_base_limit: int
    task_effective_limit: int
    task_tokens_used: int
    run_budget_limit: int
    run_tokens_used: int
    reserved_tokens: int
    auto_extension_count: int
    repair_rounds: int
    failure_signatures: tuple[str, ...]
    progress: ProgressEvidence
    current_task_state: str
    other_open_tasks: int
    strategy_closed: bool = False


@dataclass(frozen=True)
class BudgetDecision:
    decision: str
    reason_code: str
    reason: str
    additional_tokens: int
    effective_limit: int
    progress_summary: str
    requires_human: bool
    next_action: str
    policy_version: str = POLICY_VERSION

    @property
    def blocks_execution(self) -> bool:
        return self.decision in _BLOCKING


def policy_from_limits(orchestrator: dict | None) -> dict:
    raw = dict(DEFAULT_POLICY)
    custom = (orchestrator or {}).get("task_budget_policy") or {}
    if isinstance(custom, dict):
        raw.update({key: custom[key] for key in DEFAULT_POLICY if key in custom})
    return raw


def _decision(
    kind: str,
    reason_code: str,
    reason: str,
    *,
    ctx: BudgetContext,
    additional: int = 0,
    summary: str,
    human: bool,
    action: str,
) -> BudgetDecision:
    return BudgetDecision(
        decision=kind,
        reason_code=reason_code,
        reason=reason,
        additional_tokens=additional,
        effective_limit=ctx.task_effective_limit + additional,
        progress_summary=summary,
        requires_human=human,
        next_action=action,
    )


def evaluate_task_budget(ctx: BudgetContext, policy: dict | None = None) -> BudgetDecision:
    source = policy or {}
    if "mode" in source and "task_budget_policy" not in source:
        source = {"task_budget_policy": source}
    rules = policy_from_limits(source)
    summary = classify_progress(ctx.progress)
    if ctx.current_task_state in {"done", "cancelled", "skipped"}:
        return _decision(CONTINUE, "task_finished", "任务已结束，不再调整额度", ctx=ctx, summary=summary, human=False, action="none")
    if ctx.strategy_closed:
        return _decision(STOP_ORIGINAL_STRATEGY, "strategy_closed", "原策略已经关闭，不能重新获得基础执行空间", ctx=ctx, summary=summary, human=True, action="revise_plan")
    if rules.get("mode") == "off":
        over = ctx.task_base_limit > 0 and ctx.task_tokens_used >= ctx.task_effective_limit
        if over:
            return _decision(STOP_ORIGINAL_STRATEGY, "policy_off", "自动预算调整已关闭", ctx=ctx, summary=summary, human=True, action="revise_plan")
        return _decision(CONTINUE, "policy_off", "自动预算调整已关闭", ctx=ctx, summary=summary, human=False, action="continue")

    base = int(ctx.task_base_limit)
    used = int(ctx.task_tokens_used)
    ratio = (used / base) if base > 0 else 0.0
    ceiling = int(base * float(rules["max_original_strategy_ratio"])) if base else int(ctx.task_effective_limit)
    soft_cap = min(int(ctx.task_effective_limit), ceiling) if base else int(ctx.task_effective_limit)
    evaluation_line = int(base * float(rules["evaluation_ratio"])) if base else soft_cap
    # evaluation_ratio can only delay the checkpoint past the granted cap. 1.0 matches the cap.
    checkpoint = max(soft_cap, evaluation_line)
    if ctx.run_budget_limit and ctx.run_tokens_used >= ctx.run_budget_limit:
        return _decision(
            WAIT_FOR_BUDGET, "run_budget_exhausted",
            "项目运行预算已用完，不能再发起新的模型调用",
            ctx=ctx, summary=summary, human=True, action="increase_run_budget",
        )
    if summary == "blocked" or ctx.progress.environment_blocked:
        return _decision(REWORK_REQUIRED, "environment_blocked", "环境或外部条件阻塞，不能靠追加任务额度解决", ctx=ctx, summary=summary, human=False, action="diagnose")
    if ctx.progress.plan_gap or ctx.progress.write_set_blocked:
        return _decision(REWORK_REQUIRED, "task_definition", "任务定义或写入范围无法完成，进入局部修订", ctx=ctx, summary=summary, human=False, action="revise_task")
    if used < checkpoint:
        if ratio >= float(rules["warning_ratio"]):
            return _decision(WARN, "warning_ratio", "任务消耗达到基础额度预警线", ctx=ctx, summary=summary, human=False, action="continue")
        return _decision(CONTINUE, "within_checkpoint", "任务消耗低于当前软上限", ctx=ctx, summary=summary, human=False, action="continue")

    cap_hit = (
        base > 0 and (
            ratio >= float(rules["max_original_strategy_ratio"])
            or used >= ceiling
            or ctx.auto_extension_count >= int(rules["max_auto_extensions"])
            or soft_cap >= ceiling
        )
    )
    if summary != "progressing" or ctx.progress.repeated_signature:
        if cap_hit:
            return _decision(STOP_ORIGINAL_STRATEGY, "no_progress_at_cap", "没有有效进展，停止原策略自动扩额", ctx=ctx, summary=summary, human=True, action="revise_plan")
        if ratio >= float(rules["mandatory_review_ratio"]):
            return _decision(REASSESS, "mandatory_review", "达到强制评估线且没有足够进展", ctx=ctx, summary=summary, human=False, action="diagnose")
        return _decision(REASSESS, "no_progress", "没有有效进展，不自动追加任务额度", ctx=ctx, summary=summary, human=False, action="diagnose")
    if cap_hit:
        return _decision(STOP_ORIGINAL_STRATEGY, "strategy_cap", "已达到原策略自动扩额上限", ctx=ctx, summary=summary, human=True, action="revise_plan")
    if ratio >= float(rules["mandatory_review_ratio"]):
        # Mandatory review at this line requires verifiable movement, not just a falling failure count.
        strong = (
            ctx.progress.tests_passed_delta > 0
            or ctx.progress.acceptance_met_delta > 0
            or ctx.progress.new_verified_outputs > 0
            or ctx.progress.review_blockers_delta < 0
        )
        if not strong:
            return _decision(
                REASSESS, "mandatory_review",
                "已达到强制评估线。缺少可验证通过项，不能继续追加额度",
                ctx=ctx, summary=summary, human=False, action="diagnose",
            )

    room_to_cap = ceiling - soft_cap
    desired = max(0, min(int(base * float(rules["auto_extension_ratio"])), room_to_cap))
    sibling = int(rules["sibling_reserve_tokens"])
    room = extension_room(
        limit=ctx.run_budget_limit, used=ctx.run_tokens_used, reserved=ctx.reserved_tokens,
        other_open_tasks=ctx.other_open_tasks, sibling_reserve_tokens=sibling,
    )
    actual_room = extension_room(
        limit=ctx.run_budget_limit, used=ctx.run_tokens_used, reserved=0,
        other_open_tasks=ctx.other_open_tasks, sibling_reserve_tokens=sibling,
    )
    step = desired if not ctx.run_budget_limit else min(desired, max(0, room))
    if step <= 0:
        if ctx.run_budget_limit and room <= 0 < actual_room:
            return _decision(REASSESS, "await_reservation", "已有模型调用预留占用了剩余预算，等待结算", ctx=ctx, summary=summary, human=False, action="wait_reservation")
        if ctx.run_budget_limit and actual_room <= 0:
            return _decision(WAIT_FOR_BUDGET, "protected_reserve", "剩余项目预算要留给其他未完成任务", ctx=ctx, summary=summary, human=True, action="increase_run_budget")
        return _decision(STOP_ORIGINAL_STRATEGY, "no_extension_room", "没有可自动追加的任务额度", ctx=ctx, summary=summary, human=True, action="revise_plan")
    reason = "mandatory_review_progressing" if ratio >= float(rules["mandatory_review_ratio"]) else "progress_within_policy"
    return _decision(
        AUTO_EXTEND, reason,
        "任务有有效进展，在项目总预算内提高任务软上限",
        ctx=ctx, additional=step, summary=summary, human=False, action="continue",
    )
