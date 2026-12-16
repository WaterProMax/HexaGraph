"""Keep spend and carry soft limits across plan edits without a user checkbox."""
from __future__ import annotations

import copy
from typing import Any

from app.execution.baseline import hash_artifact


def merge_rebuilt_task(existing: dict | None, rebuilt: dict) -> dict:
    """A rebuilt card keeps spend, repairs and evidence. It does not become a zero-cost task."""
    if not existing:
        return rebuilt
    rebuilt["tokens_used"] = int(existing.get("tokens_used") or 0)
    rebuilt["repair_rounds"] = int(existing.get("repair_rounds") or 0)
    rebuilt["signatures"] = list(existing.get("signatures") or [])
    for key in ("attempt_history", "evidence", "role_memory", "assignment"):
        if existing.get(key):
            rebuilt[key] = copy.deepcopy(existing[key])
    # History stays available, but progress evidence from a changed card must
    # not approve budget for the new definition. Same card keeps active evidence.
    if existing.get("card") == rebuilt.get("card"):
        for key in ("budget_progress", "budget_hold"):
            if existing.get(key):
                rebuilt[key] = copy.deepcopy(existing[key])
    if existing.get("lineage_id"):
        rebuilt["lineage_id"] = existing["lineage_id"]
    if existing.get("lineage_tokens_used"):
        rebuilt["lineage_tokens_used"] = int(existing["lineage_tokens_used"])
    # An approved card change is a new strategy. The same card keeps a closed strategy closed.
    if existing.get("budget_strategy_closed") and existing.get("card") == rebuilt.get("card"):
        rebuilt["budget_strategy_closed"] = True
    return rebuilt


def remember_removed_task(artifacts: dict, task: dict, *, strategy_closed: bool = False) -> None:
    """Keep a removed card's identity so a renamed card cannot reset the strategy cap."""
    code = str(task.get("code") or "")
    if not code:
        return
    rows = artifacts.setdefault("task_lineage", [])
    cumulative = int(task.get("lineage_tokens_used") or 0) + int(task.get("tokens_used") or 0)
    card = task.get("card") if isinstance(task.get("card"), dict) else {}
    row = {
        "task_code": code,
        "lineage_id": str(task.get("lineage_id") or code),
        "write_set": list(card.get("write_set") or []),
        "tokens_used": int(task.get("tokens_used") or 0),
        "lineage_tokens_used": cumulative,
        "signatures": list(task.get("signatures") or []),
        "repair_rounds": int(task.get("repair_rounds") or 0),
        "strategy_closed": bool(strategy_closed or task.get("budget_strategy_closed")),
        "reason": "plan_removed",
    }
    if row not in rows:
        rows.append(row)


def inherit_lineage(
    artifacts: dict, code: str, write_set: list, *, parent: str = "", removed: set[str] | None = None,
) -> dict[str, Any]:
    """Carry policy history, never copy the parent's actual spend into children."""
    wanted = set(write_set)
    history = [row for row in artifacts.get("task_lineage") or [] if row.get("reason") == "plan_removed"]
    matches = [row for row in history if parent and row["task_code"] == parent]
    if not matches:
        matches = [row for row in history if wanted and set(row["write_set"]) == wanted]
    if not matches and wanted and removed:
        # Infer a partition only from this plan edit, not unrelated past scopes.
        matches = [row for row in history if row["task_code"] in removed and wanted < set(row["write_set"])]
    lineage_ids = {str(item.get("lineage_id") or item.get("task_code") or "") for item in matches}
    lineage_ids.discard("")
    if len(lineage_ids) != 1:
        return {"lineage_id": code, "parents": [], "strategy_closed": False, "lineage_tokens_used": 0}
    lineage_id = next(iter(lineage_ids))
    latest = max(reversed(matches), key=lambda row: int(row.get("lineage_tokens_used") or row.get("tokens_used") or 0))
    parents = list(dict.fromkeys(
        str(item.get("task_code") or "") for item in matches
        if item.get("task_code") and str(item.get("task_code")) != code
    ))
    link = {
        "task_code": code,
        "parents": parents,
        "lineage_id": lineage_id,
    }
    links = artifacts.setdefault("budget_lineage", [])
    if not any(item.get("task_code") == code and item.get("parents") == parents for item in links):
        links.append(link)
    return {
        "lineage_id": lineage_id,
        "parents": parents,
        "strategy_closed": any(bool(item.get("strategy_closed")) for item in matches),
        "repair_rounds": int(latest.get("repair_rounds") or 0),
        "signatures": list(latest.get("signatures") or []),
        "lineage_tokens_used": max(
            int(item.get("lineage_tokens_used") or item.get("tokens_used") or 0) for item in matches
        ),
    }


def note_removed_spend(artifacts: dict, task_code: str, tokens_used: int) -> None:
    spent = int(tokens_used or 0)
    if spent <= 0:
        return
    history = artifacts.setdefault("task_spend_history", [])
    if any(item.get("task_code") == task_code and int(item.get("tokens_used") or 0) == spent and item.get("reason") == "plan_removed" for item in history):
        return
    history.append({"task_code": task_code, "tokens_used": spent, "reason": "plan_removed"})


def carry_budget_records(run: Any, old_plan: dict, new_plan: dict) -> None:
    """Copy extensions for unchanged cards. Changed cards keep spend but not the extra cap."""
    old_hash, new_hash = hash_artifact(old_plan or {}), hash_artifact(new_plan or {})
    if not old_hash or old_hash == new_hash:
        return
    old_cards = {card.get("code"): card for card in (old_plan or {}).get("tasks", []) if isinstance(card, dict)}
    new_cards = {card.get("code"): card for card in (new_plan or {}).get("tasks", []) if isinstance(card, dict)}
    extensions = run.artifacts.setdefault("task_budget_extensions", [])
    carried_ids = {
        (item.get("task_code"), item.get("decision_id") or item.get("legacy_id"))
        for item in extensions
        if item.get("plan_hash") == new_hash
    }
    additions = []
    for index, item in enumerate(list(extensions)):
        if item.get("plan_hash") != old_hash:
            continue
        code = item.get("task_code")
        if code not in old_cards or code not in new_cards or old_cards.get(code) != new_cards.get(code):
            continue
        decision_id = item.get("decision_id") or f"legacy:{code}:{old_hash}:{int(item.get('additional_tokens') or 0)}:{index}"
        if (code, decision_id) in carried_ids:
            continue
        carried_ids.add((code, decision_id))
        additions.append({
            **{key: value for key, value in item.items() if key != "request"},
            "task_code": code,
            "additional_tokens": int(item.get("additional_tokens") or 0),
            "plan_hash": new_hash,
            "decision_id": decision_id,
            "actor": item.get("actor") or "owner",
            "carried_from_plan": old_hash,
            "reason": item.get("reason") or "任务卡未变，沿用原任务软上限",
        })
    extensions.extend(additions)
