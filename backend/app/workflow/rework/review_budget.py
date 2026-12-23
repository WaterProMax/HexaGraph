"""Durable reviewer request/token reservations in the single budget ledger.

One ledger (``budget_ledger.json``) is the only source of truth.  A reviewer
hold is created before the Coder starts and protects both request slots and
tokens for the independent Reviewer (initial call plus bounded format retry).
Coder requests can never consume that hold.  Every hold-to-request conversion,
settlement, release and restart reconciliation is atomic under the existing
thread lock plus the cross-process run lock.
"""
from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from app.workspace.process_lock import cross_process_lock, run_lock_path

try:  # imported lazily from call_budget to avoid import cycles
    from app.execution.call_budget import _LEDGER_LOCK, _load_ledger, _save_ledger, ledger_path
except Exception:  # pragma: no cover - only during import bootstrap
    _LEDGER_LOCK = None  # type: ignore[assignment]
    _load_ledger = _save_ledger = ledger_path = None  # type: ignore[assignment]

POLICY_VERSION = "review-repair-v2"
BUCKET_CODER = "coder"
BUCKET_REVIEWER = "reviewer"
BUCKET_OTHER = "other"


def trusted_role_bucket(role: str | None) -> str:
    """Trusted role name, never provider slot, identifies the reviewer."""
    name = str(role or "").strip()
    if name == "code_reviewer":
        return BUCKET_REVIEWER
    if name in {"coder", "tester"}:
        return BUCKET_CODER
    return BUCKET_OTHER


def budget_policy_for_run(run: Any) -> dict[str, Any] | None:
    artifacts = run.get("artifacts") if isinstance(run, dict) else getattr(run, "artifacts", None)
    if not isinstance(artifacts, dict):
        return None
    policy = artifacts.get("review_repair_policy")
    if not isinstance(policy, dict):
        return None
    budget = policy.get("budget")
    if not isinstance(budget, dict):
        return None
    run_id = str(getattr(run, "id", "") or (run.get("id") if isinstance(run, dict) else "") or "")
    valid = (
        budget.get("schema") == 1
        and str(budget.get("policy_version") or "") == POLICY_VERSION
        and str(budget.get("bound_run_id") or "") == run_id
        and policy.get("enabled") is True
        and policy.get("valid", True) is not False
    )
    if not valid:
        return None
    try:
        total_requests = int(budget["total_requests"])
        reviewer_reserved_requests = int(budget["reviewer_reserved_requests"])
        reviewer_reserved_tokens = int(budget["reviewer_reserved_tokens"])
        coder_max_requests = int(budget.get("coder_max_requests", total_requests - reviewer_reserved_requests))
        reviewer_max_attempts = int(budget.get("reviewer_max_attempts", reviewer_reserved_requests))
    except Exception:
        return None
    if total_requests < 1 or reviewer_reserved_requests < 1 or reviewer_reserved_tokens < 1:
        return None
    if reviewer_reserved_requests > total_requests or coder_max_requests < 0:
        return None
    coder_max_steps = budget.get("coder_max_steps")
    if coder_max_steps is not None:
        if isinstance(coder_max_steps, bool) or not isinstance(coder_max_steps, int) or coder_max_steps < 1 or coder_max_steps > 1000:
            return None
        if not str(budget.get("coder_task_code") or "").strip():
            return None
    response_cap = budget.get("reviewer_max_response_bytes", 1048576)
    if isinstance(response_cap, bool) or not isinstance(response_cap, int) or response_cap < 1024:
        return None
    return {
        **budget,
        "policy_version": POLICY_VERSION,
        "total_requests": total_requests,
        "reviewer_reserved_requests": reviewer_reserved_requests,
        "reviewer_reserved_tokens": reviewer_reserved_tokens,
        "coder_max_requests": coder_max_requests,
        "reviewer_max_attempts": min(reviewer_max_attempts, reviewer_reserved_requests),
        "reviewer_max_response_bytes": int(response_cap),
        "run_token_budget": int((((getattr(run, "limits", None) or {}).get("orchestrator") or {}).get("run_token_budget")) or 0),
    }


def _hold_key(run_id: str, task_code: str, attempt_id: str, policy_version: str) -> str:
    return f"hold:{run_id}:{task_code}:{attempt_id or 'attempt'}:{policy_version}"


def _active_holds(ledger: dict[str, Any], *, task_code: str | None = None) -> list[dict[str, Any]]:
    holds = []
    for record in ledger.get("records", {}).values():
        if not isinstance(record, dict) or record.get("record_kind") != "hold":
            continue
        if record.get("status") not in {"held", "active"}:
            continue
        if task_code is not None and str(record.get("task_code") or "") != task_code:
            continue
        holds.append(record)
    return holds


def request_counts(ledger: dict[str, Any], *, task_code: str | None = None) -> dict[str, int]:
    counts = {"coder": 0, "reviewer": 0, "other": 0, "total": 0}
    for record in ledger.get("records", {}).values():
        if not isinstance(record, dict) or record.get("record_kind") == "hold":
            continue
        if record.get("status") == "released":
            continue
        if task_code is not None and str(record.get("task_code") or "") != task_code:
            continue
        bucket = str(record.get("bucket") or BUCKET_OTHER)
        if bucket not in counts:
            bucket = BUCKET_OTHER
        counts[bucket] += 1
        counts["total"] += 1
    return counts


def ensure_reviewer_hold(
    run: Any,
    task: dict[str, Any] | None,
    *,
    run_dir: Path,
    attempt_id: str = "",
) -> dict[str, Any] | None:
    """Create the reviewer hold before Coder execution; idempotent per attempt."""
    policy = budget_policy_for_run(run)
    if policy is None:
        return None
    run_id = str(getattr(run, "id", "") or (run.get("id") if isinstance(run, dict) else "") or "")
    task_code = str((task or {}).get("code") or "")
    attempt = str(attempt_id or ((task or {}).get("attempt") or {}).get("attempt_id") or "")
    key = _hold_key(run_id, task_code, attempt, POLICY_VERSION)
    path = ledger_path(run_dir)
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(run_dir))):
            ledger = _load_ledger(path, run_id)
            existing = ledger["records"].get(key)
            if isinstance(existing, dict):
                return existing
            used_tokens = int(getattr(run, "tokens_used", 0) or 0) + sum(
                int(r.get("actual_tokens") or r.get("reserved") or 0)
                for r in ledger["records"].values()
                if isinstance(r, dict) and r.get("record_kind") != "hold" and r.get("status") in {"settled", "reserved", "uncertain"}
            )
            active = _active_holds(ledger)
            held_tokens = sum(int(h.get("remaining_tokens") or 0) for h in active)
            held_requests = sum(int(h.get("remaining_requests") or 0) for h in active)
            limit = policy["run_token_budget"] or 0
            if limit and used_tokens + held_tokens + policy["reviewer_reserved_tokens"] > limit:
                from app.errors import BudgetExceeded

                raise BudgetExceeded("reviewer token reserve does not fit run_token_budget")
            # Task limit must retain the reviewer reserve as well.
            if task is not None:
                try:
                    from app.execution.call_budget import effective_task_limit

                    task_limit = int(effective_task_limit(run, task) or 0)
                except Exception:
                    task_limit = 0
                task_used = int(task.get("tokens_used") or 0)
                task_hold = sum(int(h.get("remaining_tokens") or 0) for h in active if str(h.get("task_code") or "") == task_code)
                if task_limit and task_used + task_hold + policy["reviewer_reserved_tokens"] > task_limit:
                    from app.errors import BudgetExceeded

                    raise BudgetExceeded("reviewer token reserve does not fit task budget")
            total_requests = int(policy["total_requests"])
            if len([r for r in ledger["records"].values() if isinstance(r, dict) and r.get("record_kind") != "hold" and r.get("status") != "released"]) + held_requests + policy["reviewer_reserved_requests"] > total_requests:
                from app.errors import BudgetExceeded

                raise BudgetExceeded("reviewer request reserve does not fit total request quota")
            record = {
                "record_kind": "hold",
                "request_id": key,
                "reservation_key": key,
                "bucket": BUCKET_REVIEWER,
                "role": "code_reviewer",
                "status": "held",
                "run_id": run_id,
                "task_code": task_code,
                "attempt_id": attempt,
                "policy_version": POLICY_VERSION,
                "original_requests": int(policy["reviewer_reserved_requests"]),
                "remaining_requests": int(policy["reviewer_reserved_requests"]),
                "original_tokens": int(policy["reviewer_reserved_tokens"]),
                "remaining_tokens": int(policy["reviewer_reserved_tokens"]),
                "reserved": int(policy["reviewer_reserved_tokens"]),
                "held_by": "reviewer_budget",
                "created_at": time.time(),
                "created_at_iso": _now(),
            }
            ledger["records"][key] = record
            _save_ledger(path, ledger)
            return record


def convert_hold_for_request(
    ledger: dict[str, Any],
    *,
    run_id: str,
    task_code: str,
    attempt_id: str,
    role: str,
    reserved: int,
) -> dict[str, Any] | None:
    """Atomically consume one reviewer slot + token hold for a provider call."""
    if trusted_role_bucket(role) != BUCKET_REVIEWER:
        return None
    for record in _active_holds(ledger, task_code=task_code):
        if str(record.get("attempt_id") or "") != str(attempt_id or "") and record.get("attempt_id") and attempt_id:
            continue
        if int(record.get("remaining_requests") or 0) < 1:
            continue
        if int(record.get("remaining_tokens") or 0) < int(reserved):
            continue
        record["remaining_requests"] = int(record["remaining_requests"]) - 1
        record["remaining_tokens"] = int(record["remaining_tokens"]) - int(reserved)
        if int(record["remaining_requests"]) <= 0:
            record["status"] = "consumed" if int(record.get("remaining_tokens") or 0) <= 0 else record.get("status", "held")
        elif int(record["remaining_tokens"]) <= 0:
            record["status"] = "consumed"
        return record
    return None


def return_unused_to_hold(ledger: dict[str, Any], record: dict[str, Any], *, reserved: int, actual_tokens: int) -> None:
    hold = ledger.get("records", {}).get(str(record.get("held_by") or ""))
    if not isinstance(hold, dict) or hold.get("record_kind") != "hold":
        return
    unused = max(int(reserved) - int(actual_tokens), 0)
    if unused:
        hold["remaining_tokens"] = min(
            int(hold.get("original_tokens") or 0),
            int(hold.get("remaining_tokens") or 0) + unused,
        )
    if int(hold.get("remaining_requests") or 0) > 0 and int(hold.get("remaining_tokens") or 0) > 0:
        hold["status"] = "held"
    elif int(hold.get("remaining_requests") or 0) <= 0:
        hold["status"] = "consumed"


def return_slot_to_hold(ledger: dict[str, Any], record: dict[str, Any], *, reserved: int) -> None:
    hold = ledger.get("records", {}).get(str(record.get("held_by") or ""))
    if not isinstance(hold, dict) or hold.get("record_kind") != "hold":
        return
    hold["remaining_requests"] = int(hold.get("remaining_requests") or 0) + 1
    hold["remaining_tokens"] = min(
        int(hold.get("original_tokens") or 0),
        int(hold.get("remaining_tokens") or 0) + int(reserved),
    )
    hold["status"] = "held"


def finalize_reviewer_hold(
    run: Any,
    *,
    run_dir: Path,
    task_code: str,
    attempt_id: str = "",
    reason: str = "terminal",
) -> list[str]:
    """Release unused hold at an explicit terminal decision (never uncertain)."""
    policy = budget_policy_for_run(run)
    if policy is None:
        return []
    run_id = str(getattr(run, "id", "") or (run.get("id") if isinstance(run, dict) else "") or "")
    path = ledger_path(run_dir)
    released: list[str] = []
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(run_dir))):
            ledger = _load_ledger(path, run_id)
            for key, hold in ledger["records"].items():
                if not isinstance(hold, dict) or hold.get("record_kind") != "hold":
                    continue
                if str(hold.get("task_code") or "") != str(task_code or ""):
                    continue
                if attempt_id and str(hold.get("attempt_id") or "") not in {"", attempt_id}:
                    continue
                if hold.get("status") not in {"held", "active"}:
                    continue
                # Never release a hold while an associated provider request is
                # still reserved or uses-unknown (possibly billed).
                if any(
                    isinstance(r, dict) and r.get("record_kind") == "request"
                    and r.get("held_by") == key and r.get("status") in {"reserved", "uncertain"}
                    for r in ledger["records"].values()
                ):
                    continue
                hold["status"] = "released"
                hold["remaining_requests"] = 0
                hold["remaining_tokens"] = 0
                hold["released_at"] = _now()
                hold["release_reason"] = reason
                released.append(key)
            if released:
                _save_ledger(path, ledger)
    return released


def budget_reservation_summary(run: Any, *, run_dir: Path) -> dict[str, Any]:
    policy = budget_policy_for_run(run) or {}
    run_id = str(getattr(run, "id", "") or (run.get("id") if isinstance(run, dict) else "") or "")
    ledger = _load_ledger(ledger_path(run_dir), run_id) if run_dir else {"records": {}}
    holds = _active_holds(ledger)
    counts = request_counts(ledger)
    return {
        "policy": policy,
        "request_counts": counts,
        "holds": [
            {
                "request_id": h.get("request_id"),
                "task_code": h.get("task_code"),
                "attempt_id": h.get("attempt_id"),
                "status": h.get("status"),
                "remaining_requests": h.get("remaining_requests"),
                "remaining_tokens": h.get("remaining_tokens"),
            }
            for h in holds
        ],
        "remaining_requests": (
            max(int(policy["total_requests"]) - counts["total"] - sum(int(h.get("remaining_requests") or 0) for h in holds), 0)
            if policy else 0
        ),
        "remaining_reviewer_requests": sum(int(h.get("remaining_requests") or 0) for h in holds),
        "remaining_reviewer_tokens": sum(int(h.get("remaining_tokens") or 0) for h in holds),
    }


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


__all__ = [
    "BUCKET_CODER", "BUCKET_OTHER", "BUCKET_REVIEWER", "POLICY_VERSION",
    "budget_policy_for_run", "budget_reservation_summary", "convert_hold_for_request",
    "ensure_reviewer_hold", "finalize_reviewer_hold", "request_counts",
    "return_slot_to_hold", "return_unused_to_hold", "trusted_role_bucket",
]

def effective_coder_step_limit(run: Any, task_code: str, card: Any) -> tuple[int, str]:
    """Return effective Coder loop step limit and fail-closed error text."""
    base = int(
        getattr(getattr(card, "budget", None), "max_tool_steps", None)
        or ((getattr(run, "limits", None) or {}).get("orchestrator") or {}).get("max_tool_steps")
        or 30
    )
    artifacts = getattr(run, "artifacts", None) or {}
    raw = artifacts.get("review_repair_policy") if isinstance(artifacts, dict) else None
    if not isinstance(raw, dict):
        return base, ""
    budget = raw.get("budget")
    if not isinstance(budget, dict):
        return base, ""
    if "coder_max_steps" not in budget and "coder_task_code" not in budget:
        return base, ""
    policy = budget_policy_for_run(run)
    if policy is None:
        return base, "Coder 步数策略无效/错绑/被篡改，拒绝降级执行"
    declared_task = str(budget.get("coder_task_code") or "").strip()
    if not declared_task or declared_task != str(task_code):
        return base, "Coder 步数策略仅能绑定指定任务，任务不匹配拒绝执行"
    if "coder_max_steps" not in budget:
        return base, "Coder 步数策略缺少 coder_max_steps"
    target = int(policy["coder_max_steps"])
    if target < base:
        return base, "Coder 步数策略不得低于任务卡既有步数限制"
    return target, ""


REVIEW_RETRY_USER_MAX_BYTES = 16384


def reviewer_reserve_requirement(messages: list[dict[str, Any]], schema: dict[str, Any] | None,
                                max_tokens: int, response_cap: int) -> int:
    """Hard reserve upper bound for initial + one format-correction request.

    Uses actual serialized initial messages/schema bytes. For the correction
    attempt it accounts for worst-case JSON escaping of an arbitrary UTF-8
    response bounded by ``response_cap`` bytes (control bytes may expand 6x)
    and a bounded retry-user message (``REVIEW_RETRY_USER_MAX_BYTES``, also
    escaped up to 6x). It never assumes a bytes-per-token ratio.
    """
    from app.execution.call_budget import request_input_upper_bound
    first_input = request_input_upper_bound(messages, None, schema)
    retry_bytes = 6 * max(int(response_cap), 0) + 6 * REVIEW_RETRY_USER_MAX_BYTES + 4096
    second_input = first_input + retry_bytes
    return (first_input + int(max_tokens)) + (second_input + int(max_tokens))


def reviewer_hold_sufficient(run: Any, task: dict[str, Any], *, run_dir: Path, attempt_id: str,
                             required: int) -> tuple[bool, str, dict[str, Any] | None]:
    policy = budget_policy_for_run(run)
    if policy is None:
        return False, "Reviewer 预算策略缺失或无效", None
    run_id = str(getattr(run, "id", "") or "")
    path = ledger_path(run_dir)
    from app.workspace.process_lock import cross_process_lock, run_lock_path
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(run_dir))):
            ledger = _load_ledger(path, run_id)
            holds = _active_holds(ledger, task_code=str(task.get("code") or ""))
            attempt_key = str(attempt_id or "").strip()
            if not attempt_key:
                return False, "缺少 attempt_id，禁止借用其他 attempt 的 Reviewer 预留", None
            hold = next((h for h in holds if str(h.get("attempt_id") or "") == attempt_key), None)
            if hold is None:
                return False, "未找到本 attempt 的 Reviewer 预留 hold（禁止借用其他 attempt 预留）", None
            if int(hold.get("remaining_requests") or 0) < 2:
                return False, "Reviewer 两次请求预留不足", hold
            if int(hold.get("remaining_tokens") or 0) < int(required):
                return False, f"Reviewer token 预留不足：需要 {required}，剩余 {hold.get('remaining_tokens')}", hold
            return True, "", hold
