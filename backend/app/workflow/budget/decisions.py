"""Apply an auto extension once. The same checkpoint cannot credit twice."""
from __future__ import annotations

import hashlib
from typing import Any

from app.workflow.budget.policy import AUTO_EXTEND, POLICY_VERSION, BudgetDecision


def checkpoint_id(run_id: str, lineage_id: str, evidence_id: str, source_attempt_id: str = "") -> str:
    """Evidence identity only. Amounts, caps and reasons are decision results, not new evidence."""
    raw = f"{run_id}|{lineage_id}|{source_attempt_id}|{evidence_id}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def count_auto_extensions(artifacts: dict) -> int:
    """One decision id is one adjustment, even if a plan revision copied the row."""
    seen: set[str] = set()
    for index, item in enumerate(artifacts.get("task_budget_extensions") or []):
        if item.get("actor") != "orchestrator":
            continue
        seen.add(str(item.get("decision_id") or f"{item.get('task_code')}:{index}"))
    return len(seen)


def apply_auto_extension(
    artifacts: dict,
    *,
    task_code: str,
    plan_hash: str,
    revision: int,
    used: int,
    decision: BudgetDecision,
    now: float,
    evidence_id: str = "",
    audit: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if decision.decision != AUTO_EXTEND or decision.additional_tokens <= 0:
        return None
    before_limit = decision.effective_limit - decision.additional_tokens
    audit = audit or {}
    lineage_id = str(audit.get("lineage_id") or task_code)
    decision_id = checkpoint_id(
        str(audit.get("run_id") or ""), lineage_id, evidence_id, str(audit.get("source_attempt_id") or ""),
    )
    extensions = artifacts.setdefault("task_budget_extensions", [])
    for item in extensions:
        if item.get("decision_id") == decision_id:
            return None
        if (
            evidence_id
            and item.get("actor") == "orchestrator"
            and str(item.get("evidence_id") or "") == evidence_id
            and str(item.get("lineage_id") or item.get("task_code") or "") in {lineage_id, task_code}
        ):
            return None
    row = {
        "task_code": task_code,
        "additional_tokens": decision.additional_tokens,
        "plan_hash": plan_hash,
        "actor": "orchestrator",
        "decision_id": decision_id,
        "reason_code": decision.reason_code,
        "reason": decision.reason,
        "policy_version": decision.policy_version or POLICY_VERSION,
        "before_limit": before_limit,
        "after_limit": decision.effective_limit,
        "actual_used": used,
        "approved_at": now,
        "evidence_id": evidence_id,
    }
    for key in ("attempt_id", "run_id", "source_attempt_id", "run_available", "reserved_tokens", "protected_tokens", "lineage_id"):
        if audit and key in audit:
            row[key] = audit[key]
    extensions.append(row)
    record = {
        "decision_id": decision_id,
        "task_code": task_code,
        "plan_hash": plan_hash,
        "task_revision": revision,
        "policy_version": row["policy_version"],
        "actor": "orchestrator",
        "decision": decision.decision,
        "reason_code": decision.reason_code,
        "reason": decision.reason,
        "before_limit": row["before_limit"],
        "after_limit": row["after_limit"],
        "actual_used": used,
        "additional_tokens": decision.additional_tokens,
        "evidence_id": evidence_id,
        "created_at": now,
    }
    for key in ("attempt_id", "run_id", "source_attempt_id", "run_available", "reserved_tokens", "protected_tokens", "lineage_id"):
        if audit and key in audit:
            record[key] = audit[key]
    artifacts.setdefault("budget_decisions", []).append(record)
    return row
