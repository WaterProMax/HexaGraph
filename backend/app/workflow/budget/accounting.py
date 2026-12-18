"""Reservation ledger stored on the run snapshot. Amounts are holds, not spend."""
from __future__ import annotations


class RunBudgetExhausted(RuntimeError):
    """No remaining run budget for a new paid model call."""

    budget_stop = "exhausted"


class ReservationUnavailable(RuntimeError):
    """The run still has budget, but current holds leave no room for another call."""

    budget_stop = "reserved"


class TaskBudgetStopped(RuntimeError):
    """The task reached its soft-budget checkpoint and the policy blocks another call."""

    budget_stop = "task"


class BudgetAccountingUnavailable(RunBudgetExhausted):
    """A settlement could not be persisted. No later paid call may start."""

    budget_stop = "accounting"


def reservation_rows(artifacts: dict) -> list:
    rows = artifacts.setdefault("budget_reservations", [])
    if not isinstance(rows, list):
        artifacts["budget_reservations"] = []
        return artifacts["budget_reservations"]
    return rows


def outstanding_tokens(artifacts: dict) -> int:
    return sum(int(row.get("amount") or 0) for row in reservation_rows(artifacts) if row.get("status") == "open")


def try_reserve(artifacts: dict, *, limit: int, used: int, amount: int, task_code: str, reservation_id: str) -> dict | None:
    rows = reservation_rows(artifacts)
    existing = next((row for row in rows if row.get("id") == reservation_id), None)
    if existing:
        return existing if existing.get("status") == "open" else None
    if limit <= 0:
        row = {"id": reservation_id, "task_code": task_code, "amount": 0, "status": "open", "unlimited": True}
        rows.append(row)
        return row
    available = limit - int(used) - outstanding_tokens(artifacts)
    if available <= 0:
        return None
    hold = min(int(amount), available)
    row = {"id": reservation_id, "task_code": task_code, "amount": hold, "status": "open"}
    rows.append(row)
    return row


def settle(artifacts: dict, reservation_id: str, actual: int, outcome: str) -> int:
    """Release or charge one hold. Return tokens that must still be added to used.

    Completed calls already recorded actual usage, so the hold is only released.
    A timeout with no reported usage charges the hold once. Any later settle is a no-op.
    """
    row = next((item for item in reservation_rows(artifacts) if item.get("id") == reservation_id), None)
    if not row or row.get("status") != "open":
        return 0
    actual = max(0, int(actual))
    if outcome in {"timeout", "unknown", "cancelled"} and actual <= 0:
        row["status"] = "charged"
        row["actual"] = int(row.get("amount") or 0)
        return int(row["actual"])
    row["status"] = "settled" if actual or outcome == "completed" else "released"
    row["actual"] = actual
    return 0


def release_open(artifacts: dict, *, reason: str) -> list[dict]:
    released = []
    for row in reservation_rows(artifacts):
        if row.get("status") != "open":
            continue
        row["status"] = "released"
        row["release_reason"] = reason
        released.append(row)
    return released
