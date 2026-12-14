from __future__ import annotations

from app.errors import IllegalTransition

TASK_STATES = (
    "pending",
    "ready",
    "running",
    "verifying",
    "done",
    "failed",
    "needs_human",
    "blocked",
    "skipped",
    "cancelled",
    "stale",
)

# Architecture.md 9.1
TASK_TRANSITIONS: dict[tuple[str, str], str] = {
    ("pending", "deps_met"): "ready",
    ("ready", "scheduled"): "running",
    ("running", "code_finished"): "verifying",
    ("verifying", "defect_repair"): "running",
    ("verifying", "accepted"): "done",
    ("verifying", "env_or_conflict"): "failed",
    ("running", "env_fail"): "failed",
    ("failed", "retry"): "running",
    ("failed", "over_limit"): "needs_human",
    ("running", "budget_or_stuck"): "needs_human",
    ("verifying", "repair_exceeded"): "needs_human",
    ("pending", "upstream_bad"): "blocked",
    ("ready", "upstream_bad"): "blocked",
    ("blocked", "upstream_ok"): "pending",
    ("needs_human", "human_retry"): "running",
    ("needs_human", "human_skip"): "skipped",
    ("pending", "human_skip"): "skipped",
    ("ready", "human_skip"): "skipped",
    ("running", "human_skip"): "skipped",
    ("verifying", "human_skip"): "skipped",
    ("failed", "human_skip"): "skipped",
    ("blocked", "human_skip"): "skipped",
    ("needs_human", "force_pass"): "done",
    ("failed", "force_pass"): "done",
    # P5: a rejected module acceptance / defect returns the task to a repairable
    # state.  ``failed`` is already retryable ("failed" + "retry" -> "running");
    # force-pass is not opened by this edge.
    ("done", "defect_found"): "failed",
    ("verifying", "defect_found"): "failed",
    ("failed", "defect_found"): "failed",
    ("pending", "cancel"): "cancelled",
    ("ready", "cancel"): "cancelled",
    ("running", "cancel"): "cancelled",
    ("verifying", "cancel"): "cancelled",
    ("failed", "cancel"): "cancelled",
    ("blocked", "cancel"): "cancelled",
    ("needs_human", "cancel"): "cancelled",
    ("stale", "cancel"): "cancelled",
    ("done", "change_impact"): "stale",
    ("stale", "change_approved"): "ready",
    ("verifying", "merge_conflict"): "blocked",
    ("running", "merge_conflict"): "blocked",
    ("blocked", "conflict_resolved"): "ready",
    ("blocked", "conflict_failed"): "needs_human",
    ("running", "task_issue"): "needs_human",
    ("verifying", "task_issue"): "needs_human",
    ("ready", "task_issue"): "needs_human",
    ("running", "repair_exceeded"): "needs_human",
    ("ready", "human_pause"): "pending",
    # Card 3: explicit human reconciliation after a crash. Never automatic.
    ("running", "reconcile_accepted"): "done",
    ("verifying", "reconcile_accepted"): "done",
    ("ready", "reconcile_accepted"): "done",
    ("running", "reconcile_failed"): "failed",
    ("verifying", "reconcile_failed"): "failed",
    ("ready", "reconcile_failed"): "failed",
    # 对"已跳过/排队中"的任务做人工 reconcile 裁决后同样落到 failed，
    # 使既有 human retry 通道可以安全重跑（需要人工决定+理由+风险确认）。
    ("skipped", "reconcile_failed"): "failed",
    ("pending", "reconcile_failed"): "failed",
    ("done", "reconcile_failed"): "failed",
    ("running", "interrupted"): "ready",
    ("verifying", "interrupted"): "ready",
    # Rework closed loop (RW-01): a problem owns its own blocker.  These events
    # are guarded by app.workflow.rework.policy before they are applied; the
    # table only records the legal state shapes.
    ("pending", "problem_blocked"): "blocked",
    ("ready", "problem_blocked"): "blocked",
    ("running", "problem_blocked"): "blocked",
    ("verifying", "problem_blocked"): "blocked",
    ("blocked", "problem_unblocked"): "pending",
    # A repair attempt may reopen a task that previously finished or failed.
    # ``repair_requested`` is deliberately separate from human retry so the
    # service can stamp purpose=repair and re-check baseline/authorization.
    ("done", "repair_requested"): "ready",
    ("failed", "repair_requested"): "ready",
    ("needs_human", "repair_requested"): "ready",
    ("blocked", "repair_requested"): "ready",
    ("stale", "repair_requested"): "ready",
    ("ready", "repair_requested"): "ready",
    ("failed", "recovery_approved"): "pending",
    ("needs_human", "recovery_approved"): "pending",
    # Verification is an attempt purpose, not a terminal shortcut: the task
    # stays in verifying while the dedicated reverify attempt runs.
    ("verifying", "verification_requested"): "verifying",
    ("verifying", "verification_failed"): "failed",
}

TASK_EVENTS = tuple(sorted({event for _, event in TASK_TRANSITIONS}))


def can_transition(state: str, event: str) -> bool:
    return (state, event) in TASK_TRANSITIONS


def next_task_state(state: str, event: str) -> str:
    key = (state, event)
    if key not in TASK_TRANSITIONS:
        raise IllegalTransition(f"illegal task transition: {state} + {event}")
    return TASK_TRANSITIONS[key]
