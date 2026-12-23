"""Phase 6A A4: atomic request budget reservation, restart safety, shared caps."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.agents.runtime import RoleRegistry
from app.errors import BudgetExceeded, GrantRejected
from app.execution.call_budget import (
    BUDGET_CONTEXT,
    effective_task_limit,
    ledger_path,
    pending_tokens,
    reserve_request,
    settle_request,
)
from app.execution.baseline import hash_artifact
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.rework.retry import auto_rework_decision, tool_loop_detected, step_limit_continuation


class _CountingProvider(ScriptedProvider):
    def __init__(self, queue=None) -> None:
        super().__init__(queue)
        self.entered = 0

    async def complete(self, slot, messages, **kwargs):
        self.entered += 1
        return await super().complete(slot, messages, **kwargs)


class _BlockingProvider(_CountingProvider):
    def __init__(self, queue=None) -> None:
        super().__init__(queue)
        self.entered_event = asyncio.Event()
        self.release_event = asyncio.Event()

    async def complete(self, slot, messages, **kwargs):
        self.entered += 1
        self.calls.append({"slot": slot, "messages": messages, "schema": None, "tools": kwargs.get("tools")})
        self.entered_event.set()
        await self.release_event.wait()
        if not self.queue:
            raise RuntimeError("scripted queue empty")
        # return directly without re-incrementing entered
        item = self.queue.pop(0)
        from app.llm.types import LLMResult
        if isinstance(item, dict):
            return LLMResult(
                text=str(item.get("text") or "ok"),
                parsed=item,
                model=slot,
                tokens_in=int(item.get("tokens_in") or 0),
                tokens_out=int(item.get("tokens_out") or 0),
            )
        return item


class _RetryableError(Exception):
    status_code = 429


def _card() -> TaskCard:
    return TaskCard(
        code="T-01", title="Budget task", kind="impl", module="M1", sources=["F1"],
        description="Atomic budget reservation", write_set=["src"],
        outputs=["src/a.txt"], depends_on=[], points=1, priority="P0", role="coder",
        acceptance=[AcceptanceCheck(
            cmd=["node", "--test", "tests/a.test.cjs"],
            pass_criteria="pass", from_criterion="F1",
        )],
    )


async def _env(tmp_path, provider=None, *, queue=None):
    provider = provider or _CountingProvider(queue if queue is not None else [{"text": "ok", "tokens_in": 10, "tokens_out": 5}])
    bench = Workbench(
        Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
        project_auto_push=False,
    )
    project = bench.create_project("phase6a-budget")
    run = bench.create_run(project["id"], "budget reservation")
    graph = TaskGraph(tasks=[_card()])
    run.artifacts["plan"] = graph.model_dump()
    bench._materialize_tasks(run)
    bench._persist_snapshot(run)
    return bench, run, provider


def _ledger(bench, run):
    path = ledger_path(bench.run_directory(run))
    if not path.exists():
        return {"records": {}}
    return json.loads(path.read_text(encoding="utf-8"))


async def test_concurrent_calls_cannot_both_spend_same_remaining_budget(tmp_path):
    provider = _BlockingProvider([{"text": "ok", "tokens_in": 10, "tokens_out": 20}])
    bench, run, provider = await _env(tmp_path / "data", provider=provider)
    task = run.tasks["T-01"]
    run.limits["orchestrator"]["run_token_budget"] = 3500
    messages = [{"role": "user", "content": "x" * 200}]

    async def call_once():
        with bench._usage_scope(run, task):
            return await bench.gateway.complete("coder", messages, max_tokens=1500)

    first = asyncio.create_task(call_once())
    await asyncio.wait_for(provider.entered_event.wait(), 2)
    # The first request already reserved its bound; the second individually fits
    # in the original remaining budget but cannot fit alongside the reservation.
    with pytest.raises(BudgetExceeded):
        await call_once()
    assert provider.entered == 1, "refused request must never enter the provider"
    provider.release_event.set()
    result = await first
    assert result.text == "ok"
    assert provider.entered == 1
    ledger = _ledger(bench, run)
    records = list(ledger["records"].values())
    assert len(records) == 1
    assert records[0]["status"] == "settled" and records[0]["actual_tokens"] == 30
    assert run.tasks["T-01"]["tokens_used"] == 30
    await bench.close()


async def test_retry_and_fallback_each_reserve_and_settle_once(tmp_path):
    # Retry: first attempt fails with unknown usage (retained), second succeeds.
    provider = _CountingProvider([
        _RetryableError("rate limited"),
        {"text": "ok", "tokens_in": 5, "tokens_out": 7},
    ])
    bench, run, provider = await _env(tmp_path / "retry", provider=provider)
    task = run.tasks["T-01"]
    with bench._usage_scope(run, task):
        result = await bench.gateway.complete(
            "coder", [{"role": "user", "content": "retry"}], max_tokens=1000,
        )
    assert result.text == "ok"
    assert provider.entered == 2
    records = sorted(_ledger(bench, run)["records"].values(), key=lambda r: int(r["seq"]))
    assert [r["status"] for r in records] == ["uncertain", "settled"]
    assert records[0]["actual_tokens"] == 0 and records[0]["reserved"] > 0
    assert records[1]["actual_tokens"] == 12
    assert run.tokens_used == 12 and task["tokens_used"] == 12
    # Settling the same request id again cannot double count.
    ctx = BUDGET_CONTEXT.get() or None
    assert ctx is None
    await bench.close()

    # Fallback after three retryable primary failures is a separate reservation.
    provider = _CountingProvider([
        _RetryableError("rate limited"), _RetryableError("rate limited"),
        _RetryableError("rate limited"), {"text": "fallback", "tokens_in": 3, "tokens_out": 4},
    ])
    bench, run, provider = await _env(tmp_path / "fallback", provider=provider)
    task = run.tasks["T-01"]
    run.limits["orchestrator"]["run_token_budget"] = 20_000
    with bench._usage_scope(run, task):
        result = await bench.gateway.complete(
            "coder", [{"role": "user", "content": "fallback"}], max_tokens=1000,
        )
    assert result.text == "fallback"
    assert provider.entered == 4
    records = sorted(_ledger(bench, run)["records"].values(), key=lambda r: int(r["seq"]))
    assert len(records) == 4
    assert [r["status"] for r in records] == ["uncertain", "uncertain", "uncertain", "settled"]
    assert len({r["request_id"] for r in records}) == 4
    assert records[-1]["actual_tokens"] == 7 and records[-1]["applied"] is True
    assert run.tokens_used == 7
    assert bench.gateway.stats["calls"] == 1 and bench.gateway.stats["fallbacks"] == 1
    assert pending_tokens(ledger_path(bench.run_directory(run)), run.id, task_code="T-01") == sum(
        r["reserved"] for r in records[:3]
    )
    # Double settle is a no-op keyed by request id.
    from app.execution.call_budget import BudgetContext
    ctx = BudgetContext(bench, run, task, bench.run_directory(run))
    before = json.dumps(_ledger(bench, run), sort_keys=True)
    settle_request(ctx, records[-1]["request_id"], tokens_in=999, tokens_out=999, usage_known=True, model="other")
    assert json.dumps(_ledger(bench, run), sort_keys=True) == before
    await bench.close()


async def test_uncertain_usage_survives_restart_and_blocks_overspend(tmp_path):
    provider = _CountingProvider([ValueError("provider rejected")])
    bench, run, provider = await _env(tmp_path / "restart", provider=provider)
    task = run.tasks["T-01"]
    run.limits["orchestrator"]["run_token_budget"] = 3000
    bench._persist_snapshot(run)
    messages = [{"role": "user", "content": "x" * 200}]
    # Slot "fast" has no fallback and custom max_tokens keeps the bound small.
    with pytest.raises(Exception):
        with bench._usage_scope(run, task):
            await bench.gateway.complete("fast", messages, max_tokens=1500)
    assert provider.entered == 1
    ledger = _ledger(bench, run)
    records = list(ledger["records"].values())
    assert len(records) == 1
    assert records[0]["status"] == "uncertain" and records[0]["usage_known"] is False
    reserved = records[0]["reserved"]
    assert reserved > 1500 and records[0]["applied"] is False
    assert run.tokens_used == 0
    bench._persist_snapshot(run)
    await bench.close()

    provider2 = _CountingProvider([{"text": "must not run", "tokens_in": 1, "tokens_out": 1}])
    restored = Workbench(
        Gateway(load_models(), provider2), RoleRegistry(load_roles()), tmp_path / "restart",
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
        project_auto_push=False,
    )
    try:
        current = restored.runs[run.id]
        current_task = current.tasks["T-01"]
        current.limits["orchestrator"]["run_token_budget"] = reserved + 500
        with pytest.raises(BudgetExceeded):
            with restored._usage_scope(current, current_task):
                await restored.gateway.complete("fast", messages, max_tokens=1500)
        assert provider2.entered == 0
        after = _ledger(restored, current)
        kept = list(after["records"].values())[0]
        assert kept["status"] == "uncertain" and kept["reserved"] == reserved
        assert pending_tokens(ledger_path(restored.run_directory(current)), current.id) == reserved
    finally:
        await restored.close()


async def test_auth_revoke_or_insufficient_budget_makes_zero_provider_calls(tmp_path):
    provider = _CountingProvider([{"text": "must not run"}])
    bench, run, provider = await _env(tmp_path / "refuse", provider=provider)
    task = run.tasks["T-01"]
    messages = [{"role": "user", "content": "x" * 100}]
    run.limits["orchestrator"]["run_token_budget"] = 100
    with pytest.raises(BudgetExceeded):
        with bench._usage_scope(run, task):
            await bench.gateway.complete("coder", messages, max_tokens=1000)
    assert provider.entered == 0
    assert _ledger(bench, run)["records"] == {}
    run.limits["orchestrator"]["run_token_budget"] = 20_000
    bench.execution_policy = ExecutionPolicy(local_execution_authorized=False)
    with pytest.raises(GrantRejected):
        with bench._usage_scope(run, task):
            await bench.gateway.complete("coder", messages, max_tokens=1000)
    assert provider.entered == 0
    assert _ledger(bench, run)["records"] == {}
    await bench.close()


async def test_approved_extension_is_shared_by_dispatch_and_repair(tmp_path):
    provider = _CountingProvider([{"text": "ok", "tokens_in": 10, "tokens_out": 5}])
    bench, run, provider = await _env(tmp_path / "extension", provider=provider)
    task = run.tasks["T-01"]
    run.limits["orchestrator"]["run_token_budget"] = 20_000_000
    run.limits["workflow_rework"]["auto_same_baseline_repair"] = True
    task["tokens_used"] = 1_600_000
    run.tokens_used = 1_600_000
    assert bench.task_token_limit(run, task) == 1_500_000
    assert effective_task_limit(run, task) == 1_500_000
    assert bench._task_over_budget(run, task) is True
    denied = auto_rework_decision(
        run, task, "code_defect", "sig", authorized=True,
        effective_task_limit=effective_task_limit(run, task), pending_tokens=0,
    )
    assert denied["allowed"] is False and denied["reason"] == "budget_exhausted"
    with pytest.raises(BudgetExceeded):
        with bench._usage_scope(run, task):
            await bench.gateway.complete("coder", [{"role": "user", "content": "x"}], max_tokens=1000)
    assert provider.entered == 0

    run.artifacts["task_budget_extensions"] = [{
        "plan_hash": hash_artifact(run.artifacts["plan"]),
        "task_code": "T-01", "additional_tokens": 500_000,
    }]
    assert bench.task_token_limit(run, task) == 2_000_000
    assert effective_task_limit(run, task) == 2_000_000
    assert bench._task_over_budget(run, task) is False
    allowed = auto_rework_decision(
        run, task, "code_defect", "sig", authorized=True,
        effective_task_limit=effective_task_limit(run, task), pending_tokens=0,
    )
    assert allowed["allowed"] is True and allowed["count"] == 1
    with bench._usage_scope(run, task):
        result = await bench.gateway.complete("coder", [{"role": "user", "content": "x"}], max_tokens=1000)
    assert result.text == "ok" and provider.entered == 1
    assert task["tokens_used"] == 1_600_015
    await bench.close()


def test_progress_allows_recheck_but_identical_tool_loop_stops():
    fail = {"name": "run_command", "status": "ok",
            "input_summary": "node --test tests/a.test.cjs", "output_summary": "exit=1; AssertionError: expected 2"}
    loop = [fail, dict(fail), dict(fail)]
    assert tool_loop_detected(loop) is True
    # A successful write between runs counts as real progress and is not a loop.
    progress = [fail, dict(fail), {
        "name": "write_file", "status": "ok", "input_summary": "src/a.txt", "output_summary": "ok",
    }, {**fail, "output_summary": "exit=1; AssertionError: expected 3"}]
    assert tool_loop_detected(progress) is False
    # Passing checks are never classified as a loop.
    passed = [{**fail, "output_summary": "exit=0; 1 passed"} for _ in range(3)]
    assert tool_loop_detected(passed) is False
    run = {"limits": {"orchestrator": {"run_token_budget": 1_000_000}}, "tokens_used": 100}
    task = {"attempt": {"baseline_hashes": {"PLAN": "plan-hash"}}}
    assert step_limit_continuation(run, task, loop)["reason"] == "no_verifiable_progress"
    first = step_limit_continuation(run, task, progress)
    assert first["allowed"] is True and first["reason"] == "once_per_baseline"
    second = step_limit_continuation(run, task, progress)
    assert second["allowed"] is False and second["reason"] == "step_limit_continuation_limit"
