"""Carry bounded execution evidence between attempts. Never confer approval."""
from __future__ import annotations

from typing import Any

from app.orchestrator.classify import failure_signature


def failure_excerpt(output: str) -> str:
    lines = output.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(("not ok ", "FAILED ", "✖ "))), 0)
    return "\n".join(line for line in lines[start:start + 24] if "duration_ms:" not in line and "location:" not in line)[:700]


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
