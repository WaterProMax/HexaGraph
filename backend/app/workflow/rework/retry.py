"""Carry bounded execution evidence between attempts. Never confer approval."""
from __future__ import annotations

from typing import Any

from app.orchestrator.classify import failure_signature


def failure_excerpt(output: str) -> str:
    lines = output.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(("not ok ", "FAILED ", "✖ "))), 0)
    return "\n".join(line for line in lines[start:start + 24] if "duration_ms:" not in line and "location:" not in line)[:700]


def historical_failure(task: dict) -> dict | None:
    """One diagnostic from the same task and baseline, never a passing result."""
    current = task.get("attempt") or {}
    if not current.get("base_commit"):
        return None
    for previous in reversed(task.get("attempt_history") or []):
        if (previous.get("attempt_id") == current.get("attempt_id")
                or previous.get("status") != "finished_failed"
                or any(previous.get(key) != current.get(key)
                       for key in ("task_code", "base_commit", "baseline_hashes", "write_set"))):
            continue
        if not (current.get("baseline_hashes") or {}).get("PLAN") and not (
            current.get("review_card_hash") and current["review_card_hash"] == previous.get("review_card_hash")
        ):
            continue
        for check in reversed(previous.get("attempt_checks") or []):
            if check["exit_code"] or check["timeout"]:
                return {"attempt_id": previous["attempt_id"], **check}
        # Older attempts only recorded a clipped, redacted head of stdout.
        for step in reversed(previous.get("execution_steps") or []):
            output = str(step.get("output_summary") or "")
            code = output.partition(";")[0].removeprefix("exit=")
            if step.get("name") == "run_command" and code.lstrip("-").isdigit() and int(code):
                return {"attempt_id": previous["attempt_id"], "command": str(step.get("input_summary"))[:200],
                        "trace_excerpt": output[:500], "truncated": True}
    return None


def retry_context(task: dict) -> str:
    """Use trace summaries only. A passing command is a hint, never proof for a new attempt."""
    history = task.get("attempt_history") or []
    current = (task.get("attempt") or {}).get("attempt_id")
    for attempt in reversed(history):
        if attempt.get("attempt_id") == current or attempt.get("status") != "finished_failed":
            continue
        info = [f"上次尝试 {attempt['attempt_id']} 的记录，仅供定位。以当前任务卡为准，必须重新验收。"]
        passed, failures, writes = [], [], []
        for step in attempt.get("execution_steps") or []:
            arg = str(step.get("input_summary") or "")[:200]
            if step.get("name") == "write_file" and step.get("status") == "ok":
                writes.append(arg.split(";")[0])
            if step.get("name") != "run_command":
                continue
            out = str(step.get("output_summary") or "")
            if out.startswith("exit=0;"):
                passed.append(arg)
            elif out:
                failures.append(arg + "\n" + failure_excerpt(out))
        if writes:
            info.append("已写入：" + "、".join(dict.fromkeys(writes[-6:])))
        if passed:
            info.append("曾通过：" + "、".join(dict.fromkeys(passed[-6:])))
        if failures:
            info.append("失败命令与断言：\n" + "\n".join(failures[-3:]))
        if len(info) > 1:
            return "\n".join(info)
    return ""


def repeated_failure(task: dict, output: str) -> bool:
    """Break deterministic loops only on the same task/input baseline with the same failure."""
    attempt = task.get("attempt") or {}
    checks = [step for step in attempt.get("execution_steps", []) if step.get("name") == "run_command"]
    last_error = next((s for s in reversed(checks) if str(s.get("output_summary", "")).startswith("exit=")
                       and not s["output_summary"].startswith("exit=0;")), {})
    failure = failure_excerpt(output)
    if output == "max tool steps" and last_error:
        failure += str(last_error.get("input_summary")) + failure_excerpt(last_error["output_summary"])
    if task.get("review_issues") and any(issue.get("blocking") for issue in task["review_issues"]):
        failure += str(task["review_issues"])[:1200]
    signature = failure_signature(failure)
    if not attempt.get("attempt_id"):
        return False
    key = (str(attempt.get("integration_ref_sha")), str((attempt.get("baseline_hashes") or {}).get("PLAN")), signature)
    state = task.get("retry_failure") or {}
    if state.get("attempt_id") == attempt["attempt_id"]:
        return False
    count = int(state.get("count", 0)) + 1 if state.get("key") == list(key) else 1
    task["retry_failure"] = {"attempt_id": attempt["attempt_id"], "key": list(key), "count": count}
    return count >= 2


def classify_execution_outcome(
    *,
    output: str = "",
    exception_name: str = "",
    kind: str = "",
    error_category: str = "",
    status_code: int | None = None,
    budget_exceeded: bool = False,
    exit_code: int | None = None,
) -> str:
    """Separate ordinary code defects from env/auth/plan/budget/step-limit failures."""
    text = str(output or "").lower()
    if budget_exceeded or "token budget" in text or "预算耗尽" in text or "quota" in text:
        return "budget_exhausted"
    if str(output or "").strip() == "max tool steps":
        return "tool_step_limit"
    if status_code in {401, 403} or "authorization is missing" in text or "unauthorized" in text or "not authorized" in text:
        return "unauthorized"
    if exception_name:
        return "model_exception"
    if kind == "任务描述问题" or "plan missing" in text or "missing dependency" in text:
        return "plan_gap"
    if error_category in {"command_unavailable", "environment_failure"} or any(
        marker in text for marker in ("找不到命令", "timed out", "timeout", "connection error", "network error", "rate limit")
    ):
        return "environment_failure"
    if exit_code not in (None, 0) or any(marker in text for marker in ("assert", "failed", "syntaxerror", "traceback")):
        return "code_defect"
    return "unknown"


def auto_rework_decision(
    run: Any,
    task: dict[str, Any],
    category: str,
    signature: str,
    *,
    authorized: bool,
    effective_task_limit: int | None = None,
    pending_tokens: int = 0,
) -> dict[str, Any]:
    """Bounded, persisted auto-repair eligibility; never fabricates owner approval."""
    limits = getattr(run, "limits", None) if not isinstance(run, dict) else run.get("limits")
    limits = limits or {}
    if not authorized:
        return {"allowed": False, "reason": "authorization_required", "count": 0}
    rework_limits = (limits.get("workflow_rework") or {})
    if not bool(rework_limits.get("auto_same_baseline_repair", False)):
        return {"allowed": False, "reason": "auto_rework_disabled", "count": 0}
    if category not in {"code_defect", "test_failure", "syntax_error"}:
        return {"allowed": False, "reason": "escalation_required", "count": 0}
    orchestrator = limits.get("orchestrator") or {}
    token_limit = int(orchestrator.get("run_token_budget") or 0)
    tokens_used = int(
        (run.get("tokens_used", 0) if isinstance(run, dict) else getattr(run, "tokens_used", 0)) or 0
    )
    if token_limit and tokens_used + max(int(pending_tokens or 0), 0) >= token_limit:
        return {"allowed": False, "reason": "budget_exhausted", "count": 0}
    if effective_task_limit is None:
        card_budget = ((task.get("card") or {}).get("budget") or {})
        task_limit = int(card_budget.get("max_tokens") or 0)
    else:
        task_limit = int(effective_task_limit)
    if task_limit and int(task.get("tokens_used") or 0) + max(int(pending_tokens or 0), 0) >= task_limit:
        return {"allowed": False, "reason": "budget_exhausted", "count": 0}
    retry_state = task.get("retry_failure") or {}
    if int(retry_state.get("count") or 0) >= 2:
        return {"allowed": False, "reason": "repeated_failure", "count": 0}
    signatures = [str(item) for item in (task.get("signatures") or []) if item]
    if len(signatures) >= 2 and signatures[-1] == signatures[-2]:
        return {"allowed": False, "reason": "repeated_failure", "count": 0}
    steps = list((task.get("attempt") or {}).get("execution_steps") or [])
    if tool_loop_detected(steps):
        return {"allowed": False, "reason": "repeated_failure", "count": 0}
    max_rounds = int(orchestrator.get("max_repair_rounds") or 6)
    repaired = int(task.get("repair_rounds") or 0)
    if repaired >= max_rounds:
        return {"allowed": False, "reason": "repair_limit", "count": 0}
    # Same-origin problems/attempts/refreshes must not reset the counter; count
    # by task + failure class (ordinary code/test defect).
    key = str(task.get("code") or "") + ":" + str(category)
    state = task.get("auto_rework")
    if not isinstance(state, dict) or state.get("key") != key:
        state = {"key": key, "count": 0, "history": []}
        task["auto_rework"] = state
    count = int(state.get("count") or 0)
    if count >= 2:
        return {"allowed": False, "reason": "auto_rework_limit", "count": count}
    state["count"] = count + 1
    state.setdefault("history", []).append({
        "attempt_id": str((task.get("attempt") or {}).get("attempt_id") or ""),
        "signature": signature,
    })
    return {"allowed": True, "reason": "bounded_same_baseline_repair", "count": state["count"]}


def tool_loop_detected(steps: list[dict[str, Any]]) -> bool:
    """Detect repeated identical failing tool calls; passing checks are not loops."""
    commands = [step for step in steps if isinstance(step, dict) and step.get("name") == "run_command"]
    if len(commands) < 3:
        return False
    tail = commands[-3:]
    signature = {
        (str(step.get("input_summary") or ""), str(step.get("output_summary") or ""))
        for step in tail
    }
    if len(signature) != 1:
        return False
    output = str(tail[-1].get("output_summary") or "")
    if output.startswith("exit=0;") or " passed" in output:
        return False
    # Any successful source write between repeated failing runs is progress.
    write_positions = [
        index for index, step in enumerate(steps)
        if isinstance(step, dict) and step.get("name") == "write_file" and step.get("status") == "ok"
    ]
    return not write_positions or write_positions[-1] < len(steps) - len(commands[-3:])


def step_limit_continuation(
    run: Any,
    task: dict[str, Any],
    steps: list[dict[str, Any]],
    *,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    limits = (getattr(run, "limits", None) if not isinstance(run, dict) else run.get("limits")) or {}
    budget = int((limits.get("orchestrator") or {}).get("run_token_budget") or 0)
    used = int((getattr(run, "tokens_used", 0) if not isinstance(run, dict) else run.get("tokens_used", 0)) or 0)
    if budget and used >= budget:
        return {"allowed": False, "reason": "budget_exhausted"}
    progress = any(
        isinstance(step, dict) and (
            (step.get("name") == "write_file" and step.get("status") == "ok")
            or (step.get("name") == "run_command" and str(step.get("output_summary") or "").startswith("exit=0;"))
        )
        for step in steps
    )
    # Legacy roles only have trace summaries. A coder with version evidence
    # must also have a net change or a complete current acceptance result.
    if not progress or (evidence is not None and not evidence.get("substantive")):
        return {"allowed": False, "reason": "no_verifiable_progress"}
    baseline = str(((task.get("attempt") or {}).get("baseline_hashes") or {}).get("PLAN") or "")
    counts = task.setdefault("step_limit_continuations", {})
    used_count = int(counts.get(baseline, 0) or 0)
    if used_count >= 1:
        return {"allowed": False, "reason": "step_limit_continuation_limit"}
    counts[baseline] = used_count + 1
    return {"allowed": True, "reason": "once_per_baseline", "summary": {
        "done": False,
        "summary": "步数预算耗尽，已保存可验证进度并允许同基线续跑一次",
        "remaining_actions": ["继续完成当前任务验收", "不得扩大写集或更改需求"],
        "forbidden_scope": ["write_set 之外的文件", "删除或放宽测试断言"],
    }}


def test_path(cmd: list[str]) -> str | None:
    for prefix in (["node", "--test"], ["python", "-m", "pytest"]):
        if len(cmd) == len(prefix) + 1 and cmd[:-1] == prefix:
            return cmd[-1]
    return None


def regression_request(bench: Any, run: Any, task: dict, failures: list[dict]) -> dict | None:
    """Collect failed downstream tests. A human must confirm every scope expansion."""
    from app.execution.baseline import hash_artifact
    from app.schemas.docs import TaskCard
    from app.workflow.rework.task_revision import TaskRevisionPatch, _draft, _safe_file

    card = TaskCard.model_validate(task["card"])
    if card.role != "coder" or not failures or len(failures) > 10:
        return None
    checks = list(card.acceptance)
    paths, reasons = [], []
    for failure in failures:
        cmd = failure["cmd"]
        path = test_path(cmd)
        if not path or path in card.write_set:
            return None
        try:
            _safe_file(path, test=True)
        except ValueError:
            return None
        owners = [t["card"] for t in run.tasks.values() if t["state"] == "done" and path in t["card"]["write_set"]
                  and any(check["cmd"] == cmd for check in t["card"]["acceptance"])]
        if not owners or not any(set(owner["sources"]) & set(card.sources) for owner in owners):
            return None
        check = next(check for check in owners[0]["acceptance"] if check["cmd"] == cmd)
        checks.append(check)
        paths.append(path)
        reasons.append(path + "\n" + failure_excerpt(failure["output"])[:300])
    reason = "集成回归未通过，请核对下列测试与已批准的需求和接口。只修正已证实过时的预期，禁止删除或放宽断言。\n" + "\n".join(reasons)
    try:
        patch = TaskRevisionPatch(task_code=card.code, expected_card_hash=hash_artifact(task["card"]),
                                  write_set=[*card.write_set, *paths], acceptance=checks)
        # Validate against a stopped projection before publishing any request.
        from types import SimpleNamespace

        projected = SimpleNamespace(tasks={**run.tasks, card.code: {**task, "state": "needs_human"}},
                                    artifacts=run.artifacts, limits=run.limits)
        _draft(bench, projected, [patch], {card.code: reason})
    except ValueError:
        return None
    return {"patch": patch.model_dump(mode="json", exclude_none=True), "reason": reason[:4000],
            "regression_tests": paths}
