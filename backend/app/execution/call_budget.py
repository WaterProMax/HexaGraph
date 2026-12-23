"""Durable per-request budget reservation at the model gateway boundary.

Reservation happens synchronously before the provider is entered, so concurrent
requests cannot both spend the same remaining run/task budget.  Settlement is
keyed by one unique request id and happens once.  A request whose provider
outcome/usage is unknown keeps its reserved upper bound until reconciliation so
a restart can never turn an unknown paid request into zero cost.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.errors import BudgetExceeded
from app.orchestrator.budget import task_budget_policy
from app.workspace.process_lock import cross_process_lock, run_lock_path

_LEDGER_LOCK = threading.RLock()
_LEDGER_NAME = "budget_ledger.json"


@dataclass
class BudgetContext:
    runtime: Any
    run: Any
    task: dict[str, Any] | None
    run_dir: Path
    request_ids: list[str] = field(default_factory=list)
    completed_request_ids: list[str] = field(default_factory=list)
    authorized_callback: Any = None


BUDGET_CONTEXT: ContextVar[BudgetContext | None] = ContextVar("phase6a_budget_context", default=None)


def ledger_path(run_dir: Path) -> Path:
    return Path(run_dir) / _LEDGER_NAME


def _load_ledger(path: Path, run_id: str) -> dict[str, Any]:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("run_id") == run_id and isinstance(data.get("records"), dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return {"schema": 1, "run_id": run_id, "next_seq": 1, "records": {}}


def _save_ledger(path: Path, ledger: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
    tmp.replace(path)


def _record_pending(record: dict[str, Any]) -> int:
    if not isinstance(record, dict) or record.get("applied"):
        return 0
    status = str(record.get("status") or "")
    if status in {"released", "applied"}:
        return 0
    if status == "settled":
        return int(record.get("actual_tokens") or 0)
    if status in {"reserved", "uncertain"}:
        return int(record.get("reserved") or 0)
    return 0


def pending_tokens(path: Path, run_id: str, *, task_code: str | None = None, exclude: str = "") -> int:
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(path).parent)):
            ledger = _load_ledger(path, run_id)
            total = 0
            for request_id, record in ledger["records"].items():
                if request_id == exclude:
                    continue
                if isinstance(record, dict) and record.get("record_kind") == "hold":
                    continue
                if task_code is not None and str(record.get("task_code") or "") != task_code:
                    continue
                total += _record_pending(record)
            return total

def _effective_task_limit(run: Any, task: dict[str, Any]) -> int:
    from app.execution.authorization import active_single_task_budget_limit

    code = str(task.get("code") or "")
    cap = active_single_task_budget_limit(run, code) if code else None
    return task_budget_policy(run, task, authorization_limit=cap).effective_limit


def request_input_upper_bound(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, schema: dict[str, Any] | None) -> int:
    """Conservative UTF-8 byte upper bound for the serialized request input.

    For tokenizers a token never spans zero bytes and one byte is the worst
    case, so bytes + protocol overhead is a reliable upper bound (not a claim
    about real provider token counts).
    """
    payload = json.dumps({"messages": messages, "tools": tools, "schema": schema}, ensure_ascii=False, separators=(",", ":"))
    return len(payload.encode("utf-8")) + 512


def reserve_request(
    ctx: BudgetContext,
    *,
    slot: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    schema: dict[str, Any] | None,
    max_tokens: int,
    role: str = "",
) -> tuple[str, int, int]:
    from app.workflow.rework.review_budget import (
        budget_policy_for_run, convert_hold_for_request, request_counts,
        trusted_role_bucket,
    )

    path = ledger_path(ctx.run_dir)
    input_upper = request_input_upper_bound(messages, tools, schema)
    output_cap = max(int(max_tokens or 0), 0)
    reserved = input_upper + output_cap
    run_id = str(getattr(ctx.run, "id", ""))
    task = ctx.task
    task_code = str((task or {}).get("code") or "") or None
    attempt_id = str(((task or {}).get("attempt") or {}).get("attempt_id") or "")
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(ctx.run_dir))):
            ledger = _load_ledger(path, run_id)
            policy = budget_policy_for_run(ctx.run)
            bucket = trusted_role_bucket(role)
            active_holds = [
                r for r in ledger["records"].values()
                if isinstance(r, dict) and r.get("record_kind") == "hold"
                and r.get("status") in {"held", "active"}
            ]
            hold_tokens = sum(int(r.get("remaining_tokens") or 0) for r in active_holds)
            hold_requests = sum(int(r.get("remaining_requests") or 0) for r in active_holds)
            run_pending = sum(
                _record_pending(record) for record in ledger["records"].values()
                if isinstance(record, dict) and record.get("record_kind") != "hold"
            )
            run_limit = int((((getattr(ctx.run, "limits", None) or {}).get("orchestrator") or {}).get("run_token_budget")) or 0)
            run_used = int(getattr(ctx.run, "tokens_used", 0) or 0)
            if policy is not None:
                counts = request_counts(ledger)
                held_by = ""
                if bucket == "reviewer":
                    hold = convert_hold_for_request(
                        ledger, run_id=run_id, task_code=task_code or "",
                        attempt_id=attempt_id, role=role, reserved=reserved,
                    )
                    if hold is None:
                        raise BudgetExceeded("Reviewer 请求/token 预留不足，请求未发出；保留未决证据等待人工")
                    held_by = str(hold.get("request_id") or "")
                    # Recompute active holds after atomic hold consumption.
                    active_holds = [
                        r for r in ledger["records"].values()
                        if isinstance(r, dict) and r.get("record_kind") == "hold"
                        and r.get("status") in {"held", "active"}
                    ]
                    hold_tokens = sum(int(r.get("remaining_tokens") or 0) for r in active_holds)
                    hold_requests = sum(int(r.get("remaining_requests") or 0) for r in active_holds)
                else:
                    if counts["total"] + hold_requests + 1 > int(policy["total_requests"]):
                        raise BudgetExceeded("运行总请求额度不足（已为 Reviewer 预留请求），请求未发出")
                    if counts["coder"] + 1 > int(policy["coder_max_requests"]):
                        raise BudgetExceeded("Coder 请求额度已用尽（Reviewer 额度已保留），请求未发出")
            else:
                held_by = ""
            if run_limit and run_used + run_pending + hold_tokens + reserved > run_limit:
                remaining = max(run_limit - run_used - run_pending - hold_tokens, 0)
                raise BudgetExceeded(
                    f"运行总模型预算不足，请求未发出：当前有效剩余 {remaining} tokens，"
                    f"本次请求需预留 {reserved} tokens（输入上限 {input_upper} + 输出上限 {output_cap}）。"
                    "请等待在途请求结算，或由人工批准追加预算后重试。"
                )
            if task is not None:
                task_pending = sum(
                    _record_pending(record)
                    for record in ledger["records"].values()
                    if isinstance(record, dict) and record.get("record_kind") != "hold"
                    and str(record.get("task_code") or "") == task_code
                )
                task_hold_tokens = sum(
                    int(r.get("remaining_tokens") or 0) for r in active_holds
                    if str(r.get("task_code") or "") == task_code
                )
                task_limit = _effective_task_limit(ctx.run, task)
                task_used = int(task.get("tokens_used") or 0)
                if task_limit and task_used + task_pending + task_hold_tokens + reserved > task_limit:
                    remaining = max(task_limit - task_used - task_pending - task_hold_tokens, 0)
                    raise BudgetExceeded(
                        f"任务 {task_code} 模型预算不足，请求未发出：当前有效剩余 {remaining} tokens，"
                        f"本次请求需预留 {reserved} tokens（输入上限 {input_upper} + 输出上限 {output_cap}）。"
                        "请核对任务点数/已批准追加额度或人工处理。"
                    )
            seq = int(ledger.get("next_seq") or 1)
            request_id = f"req-{uuid.uuid4().hex}"
            ledger["next_seq"] = seq + 1
            ledger["records"][request_id] = {
                "record_kind": "request",
                "request_id": request_id,
                "seq": seq,
                "run_id": run_id,
                "task_code": task_code or "",
                "attempt_id": attempt_id,
                "slot": slot,
                "model": model,
                "role": str(role or ""),
                "bucket": bucket,
                "reservation_key": held_by or request_id,
                "held_by": held_by,
                "request_units": 1,
                "status": "reserved",
                "reserved": reserved,
                "input_upper": input_upper,
                "output_cap": output_cap,
                "actual_tokens": 0,
                "usage_known": False,
                "applied": False,
                "created_at": time.time(),
            }
            _save_ledger(path, ledger)
    ctx.request_ids.append(request_id)
    return request_id, reserved, input_upper

def settle_request(
    ctx: BudgetContext,
    request_id: str,
    *,
    tokens_in: int,
    tokens_out: int,
    usage_known: bool,
    model: str,
) -> None:
    from app.workflow.rework.review_budget import return_unused_to_hold

    path = ledger_path(ctx.run_dir)
    run_id = str(getattr(ctx.run, "id", ""))
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(ctx.run_dir))):
            ledger = _load_ledger(path, run_id)
            record = ledger["records"].get(request_id)
            if not isinstance(record, dict):
                return
            if record.get("status") in {"settled", "released"}:
                return
            record["model"] = model
            record["tokens_in"] = int(tokens_in or 0)
            record["tokens_out"] = int(tokens_out or 0)
            record["usage_known"] = bool(usage_known)
            if usage_known:
                record["status"] = "settled"
                record["actual_tokens"] = int(tokens_in or 0) + int(tokens_out or 0)
                return_unused_to_hold(ledger, record, reserved=int(record.get("reserved") or 0),
                                      actual_tokens=int(record["actual_tokens"]))
            else:
                # Unknown usage is never zero: keep the full reserved upper bound.
                record["status"] = "uncertain"
                record["actual_tokens"] = 0
            _save_ledger(path, ledger)
    if request_id not in ctx.completed_request_ids:
        ctx.completed_request_ids.append(request_id)


def mark_request_uncertain(ctx: BudgetContext, request_id: str, *, reason: str = "") -> None:
    path = ledger_path(ctx.run_dir)
    run_id = str(getattr(ctx.run, "id", ""))
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(ctx.run_dir))):
            ledger = _load_ledger(path, run_id)
            record = ledger["records"].get(request_id)
            if not isinstance(record, dict) or record.get("status") in {"settled", "released"}:
                return
            record["status"] = "uncertain"
            if reason:
                record["uncertain_reason"] = str(reason)[:300]
            _save_ledger(path, ledger)


def release_request(ctx: BudgetContext, request_id: str, *, reason: str = "") -> None:
    """Release only a request proven never sent (capability/config rejection)."""
    from app.workflow.rework.review_budget import return_slot_to_hold

    path = ledger_path(ctx.run_dir)
    run_id = str(getattr(ctx.run, "id", ""))
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(ctx.run_dir))):
            ledger = _load_ledger(path, run_id)
            record = ledger["records"].get(request_id)
            if not isinstance(record, dict) or record.get("status") != "reserved":
                return
            record["status"] = "released"
            record["release_reason"] = str(reason)[:300]
            if record.get("held_by"):
                return_slot_to_hold(ledger, record, reserved=int(record.get("reserved") or 0))
            _save_ledger(path, ledger)


def mark_scope_applied(ctx: BudgetContext) -> bool:
    path = ledger_path(ctx.run_dir)
    run_id = str(getattr(ctx.run, "id", ""))
    applied_any = False
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(ctx.run_dir))):
            ledger = _load_ledger(path, run_id)
            for request_id in ctx.request_ids:
                record = ledger["records"].get(request_id)
                if not isinstance(record, dict) or record.get("applied"):
                    continue
                if record.get("status") == "settled" and record.get("usage_known"):
                    record["applied"] = True
                    applied_any = True
            if applied_any:
                _save_ledger(path, ledger)
    return applied_any

def ledger_summary(path: Path, run_id: str) -> dict[str, Any]:
    with _LEDGER_LOCK:
        with cross_process_lock(run_lock_path(Path(path).parent)):
            ledger = _load_ledger(path, run_id)
            records = ledger["records"]
            return {
                "run_id": run_id,
                "requests": len(records),
                "reserved": sum(int(r.get("reserved") or 0) for r in records.values() if r.get("status") == "reserved"),
                "settled": sum(int(r.get("actual_tokens") or 0) for r in records.values() if r.get("status") == "settled"),
                "uncertain": sum(int(r.get("reserved") or 0) for r in records.values() if r.get("status") == "uncertain"),
                "released": sum(1 for r in records.values() if r.get("status") == "released"),
                "pending": sum(_record_pending(r) for r in records.values()),
                "records": list(records.values()),
            }

def effective_task_limit(run: Any, task: dict[str, Any]) -> int:
    return _effective_task_limit(run, task)


__all__ = [
    "BUDGET_CONTEXT",
    "BudgetContext",
    "effective_task_limit",
    "ledger_path",
    "ledger_summary",
    "mark_request_uncertain",
    "mark_scope_applied",
    "pending_tokens",
    "release_request",
    "request_input_upper_bound",
    "reserve_request",
    "settle_request",
]
