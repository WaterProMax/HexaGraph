"""Phase 6A.7: one authoritative task-budget policy for display, admission and gateway."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.execution.baseline import hash_artifact
from app.orchestrator.budget import task_budget_policy


def _run_and_task(*, used: int = 736_754, extra: list[dict] | None = None, old_extra: list[dict] | None = None):
    plan = {"tasks": [{"code": "T-01", "title": "fix paths"}]}
    plan_hash = hash_artifact(plan)
    extensions = list(extra or [])
    if old_extra:
        extensions.extend(old_extra)
    run = SimpleNamespace(
        limits={"orchestrator": {"tokens_per_point": 1_000_000, "run_token_budget": 6_000_000}},
        tokens_used=866_144,
        artifacts={"plan": plan, "task_budget_extensions": extensions},
    )
    task = {
        "code": "T-01",
        "state": "needs_human",
        "card": {"points": 3, "budget": {"max_tokens": 1_500_000}},
        "tokens_used": used,
    }
    return run, task, plan_hash


def test_historical_points_policy_is_preserved_without_authorization_cap():
    run, task, _plan_hash = _run_and_task()
    policy = task_budget_policy(run, task)
    assert policy.base_limit == 3_000_000
    assert policy.approved_extra == 0
    assert policy.policy_limit == 3_000_000
    assert policy.authorization_limit is None
    assert policy.effective_limit == 3_000_000
    assert policy.used == 736_754
    assert policy.remaining == 2_263_246


def test_c_authorization_cap_holds_763246_without_migrating_historical_policy():
    run, task, _plan_hash = _run_and_task()
    policy = task_budget_policy(run, task, authorization_limit=1_500_000)
    assert policy.policy_limit == 3_000_000
    assert policy.authorization_limit == 1_500_000
    assert policy.effective_limit == 1_500_000
    assert policy.effective_limit - policy.used == 763_246


def test_matching_plan_extension_is_counted_but_never_breaks_authorization_cap():
    run, task, plan_hash = _run_and_task()
    matching = {"plan_hash": plan_hash, "task_code": "T-01", "additional_tokens": 500_000}
    stale = {"plan_hash": "0" * 64, "task_code": "T-01", "additional_tokens": 9_000_000}
    # Build a fresh run containing both current-PLAN and stale extensions.
    run.artifacts["task_budget_extensions"] = [matching, stale]
    policy = task_budget_policy(run, task, authorization_limit=1_500_000)
    assert policy.approved_extra == 500_000
    assert policy.policy_limit == 3_500_000
    assert policy.effective_limit == 1_500_000
    assert policy.remaining == 763_246


def test_authorization_cap_lower_than_used_yields_zero_remaining():
    run, task, _plan_hash = _run_and_task()
    policy = task_budget_policy(run, task, authorization_limit=700_000)
    assert policy.effective_limit == 700_000
    assert policy.remaining == 0


def test_invalid_authorization_cap_is_rejected():
    run, task, _plan_hash = _run_and_task()
    with pytest.raises(ValueError):
        task_budget_policy(run, task, authorization_limit=0)
    with pytest.raises(ValueError):
        task_budget_policy(run, task, authorization_limit=-1)


def test_runtime_admission_gateway_and_view_share_authorized_cap(tmp_path):
    import time

    from app.api.routes import _task_budget_view
    from app.errors import BudgetExceeded
    from app.execution.authorization import activate_single_task_execution, reset_single_task_execution
    from app.execution.call_budget import BudgetContext, effective_task_limit, reserve_request
    from app.services.runtime import Workbench

    run, task, plan_hash = _run_and_task()
    run.id = "run-budget"
    run.project_id = "project-budget"
    run.artifacts["execution_profile"] = "legacy"
    run.approved_baseline_hashes = {"DESIGN": "d" * 64, "PLAN": plan_hash}
    run.artifacts["single_task_execution_authorizations"] = {
        "auth-budget": {
            "authorization_id": "auth-budget", "status": "active", "operator": "owner",
            "run_id": run.id, "project_id": run.project_id, "problem_id": "problem-budget",
            "task_code": "T-01", "plan_hash": plan_hash,
            "baseline_hashes": dict(run.approved_baseline_hashes),
            "profile": "legacy", "expires_at": time.time() + 300,
            "task_budget_limit": 1_500_000,
        }
    }
    view = _task_budget_view(run, "T-01", task)
    assert view["effective_limit"] == 3_000_000
    assert view["remaining"] == 2_263_246
    token = activate_single_task_execution("auth-budget", run.id, "problem-budget", "owner")
    try:
        assert Workbench.task_token_limit(None, run, task) == 1_500_000
        assert effective_task_limit(run, task) == 1_500_000
        ctx = BudgetContext(runtime=None, run=run, task=task, run_dir=tmp_path)
        with pytest.raises(BudgetExceeded):
            reserve_request(
                ctx, slot="coder", model="m", messages=[{"role": "user", "content": "x" * 200}],
                tools=None, schema=None, max_tokens=763_247,
            )
        assert not (tmp_path / "budget_ledger.json").exists()
    finally:
        reset_single_task_execution(token)
