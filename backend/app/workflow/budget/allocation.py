"""How much of the remaining run budget a task extension may use."""
from __future__ import annotations


def available_run_budget(limit: int, used: int, reserved: int) -> int:
    if limit <= 0:
        return 0
    return limit - int(used) - int(reserved)


def protected_future_budget(other_open_tasks: int, sibling_reserve_tokens: int) -> int:
    return max(0, int(other_open_tasks)) * max(0, int(sibling_reserve_tokens))


def extension_room(
    *,
    limit: int,
    used: int,
    reserved: int,
    other_open_tasks: int,
    sibling_reserve_tokens: int,
) -> int:
    """Room for a soft extension. A limit of 0 means the run has no hard cap."""
    if limit <= 0:
        return 2**62
    remaining = available_run_budget(limit, used, reserved)
    protected = protected_future_budget(other_open_tasks, sibling_reserve_tokens)
    return remaining - protected
