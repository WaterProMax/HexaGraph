"""Call-chain checks for the budget review. Scripted providers are not live models."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.baseline import hash_artifact
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.automation import AutomationError, next_schedule_wait
from app.workflow.budget.accounting import (
    BudgetAccountingUnavailable,
    ReservationUnavailable,
    RunBudgetExhausted,
    settle,
    try_reserve,
)


def _bench(tmp_path, provider):
    data = tmp_path / "data"
    return Workbench(
        Gateway(load_models(), provider, data_dir=data),
        RoleRegistry(load_roles()),
        data,
        project_auto_push=False,
    )


async def test_second_model_call_stops_when_the_first_spends_the_run_budget(tmp_path):
    provider = ScriptedProvider([
        {"text": "one", "tokens_in": 40, "tokens_out": 60},
        {"text": "two", "tokens_in": 20, "tokens_out": 40},
    ])
    bench = _bench(tmp_path, provider)
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 100
        with pytest.raises(RunBudgetExhausted):
            with bench._usage_scope(run):
                await bench.gateway.complete("flagship", [{"role": "user", "content": "first"}])
                assert run.tokens_used == 100
                assert bench.gateway.stats["calls"] == 1
                await bench.gateway.complete("flagship", [{"role": "user", "content": "second"}])
        assert run.tokens_used == 100
        assert bench.gateway.stats["calls"] == 1
        assert len(provider.calls) == 1
    finally:
        await bench.close()


async def test_provider_timeouts_are_charged_instead_of_released(tmp_path):
    class TimeoutProvider:
        def __init__(self):
            self.calls = []

        async def complete(self, slot, messages, **kwargs):
            self.calls.append(slot)
            raise TimeoutError("timed out")

        async def embed(self, texts):
            return []

    provider = TimeoutProvider()
    bench = _bench(tmp_path, provider)
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 1_000_000
        with bench._usage_scope(run):
            with pytest.raises(Exception):
                await bench.gateway.complete("design_author", [{"role": "user", "content": "slow"}])
        assert len(provider.calls) == 3
        assert run.tokens_used == 60_000
        assert all(row.get("status") != "open" for row in run.artifacts.get("budget_reservations") or [])
        assert any(int(row.get("amount") or 0) == 20_000 for row in run.artifacts.get("budget_ledger") or [])
    finally:
        await bench.close()


async def test_restart_replays_a_settlement_the_snapshot_missed(tmp_path):
    provider = ScriptedProvider([{"text": "done", "tokens_in": 100, "tokens_out": 25}])
    bench = _bench(tmp_path, provider)
    data = bench.data_dir
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 1_000_000
        with bench._usage_scope(run):
            await bench.gateway.complete("flagship", [{"role": "user", "content": "spend"}])
        assert run.tokens_used == 125
        snapshot = bench.run_directory(run) / "snapshot.json"
        payload = json.loads(snapshot.read_text(encoding="utf-8"))
        payload["tokens_used"] = 0
        payload["artifacts"].pop("budget_ledger", None)
        for task in (payload.get("tasks") or {}).values():
            task["tokens_used"] = 0
        snapshot.write_text(json.dumps(payload), encoding="utf-8")
    finally:
        await bench.close()

    restored = _bench(tmp_path, ScriptedProvider([]))
    try:
        run = next(item for item in restored.runs.values() if item.idea == "budget")
        assert run.tokens_used == 125
        assert any(int(row.get("amount") or 0) == 125 for row in run.artifacts.get("budget_ledger") or [])
    finally:
        await restored.close()

    again = _bench(tmp_path, ScriptedProvider([]))
    try:
        run = next(item for item in again.runs.values() if item.idea == "budget")
        assert run.tokens_used == 125
    finally:
        await again.close()
    assert data.exists()


async def test_a_temporary_reservation_does_not_pause_the_run(tmp_path, monkeypatch):
    bench = _bench(tmp_path, ScriptedProvider([]))
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 100
        assert try_reserve(run.artifacts, limit=100, used=0, amount=100, task_code="A", reservation_id="held")

        async def held(_run, _code):
            raise ReservationUnavailable("held")

        monkeypatch.setattr(bench, "_execute_task_locked", held)
        result = await bench.execute_task(run, "T01")
        assert result["kind"] == "await_reservation"
        assert run.paused is False

        async def spent(_run, _code):
            raise RunBudgetExhausted("spent")

        monkeypatch.setattr(bench, "_execute_task_locked", spent)
        result = await bench.execute_task(run, "T01")
        assert result["kind"] == "运行总预算不足"
        assert run.paused is True
    finally:
        await bench.close()


def test_unschedulable_ready_tasks_stop_after_a_few_waits():
    run = type("Run", (), {"artifacts": {}, "tasks": {"T01": {"code": "T01", "state": "ready"}}})()
    assert next_schedule_wait(run, started=[], outstanding=0) == "wait"
    assert next_schedule_wait(run, started=[], outstanding=0) == "wait"
    assert next_schedule_wait(run, started=[], outstanding=0) == "stop"
    assert next_schedule_wait(run, started=["T01"], outstanding=0) == "continue"
    run.artifacts["schedule_idle_ticks"] = 9
    assert next_schedule_wait(run, started=[], outstanding=20_000) == "wait"
    assert run.artifacts["schedule_idle_ticks"] == 0


async def test_recovery_rejects_credit_for_a_task_outside_the_recovery_set(tmp_path, monkeypatch):
    from tests.e2e.test_project_automation import setup

    bench, run, _project, gate, _provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "approve plan"})
        assert run.tasks["T01"]["state"] == "ready"
        assert bench.task_token_limit(run, run.tasks["T01"]) == 3_000_000

        async def no_execution(_run):
            return None

        monkeypatch.setattr(bench.automation, "_drive", no_execution)
        with pytest.raises(AutomationError, match="不在本次恢复范围"):
            await bench.automation.start(
                run,
                gate_id=gate["id"],
                plan_hash=hash_artifact(run.artifacts["plan"]),
                expected_revision=run.revision,
                resume_failed_tasks=True,
                additional_task_tokens={"T01": 6_000_000},
            )
        assert bench.task_token_limit(run, run.tasks["T01"]) == 3_000_000
        assert run.tasks["T01"]["state"] == "ready"
    finally:
        await bench.close()


async def test_open_reservation_is_charged_when_the_process_restarts(tmp_path):
    bench = _bench(tmp_path, ScriptedProvider([]))
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 1_000_000
        try_reserve(run.artifacts, limit=1_000_000, used=0, amount=20_000, task_code="", reservation_id="inflight")
        bench._persist_snapshot(run)
    finally:
        await bench.close()

    restored = _bench(tmp_path, ScriptedProvider([]))
    try:
        run = next(item for item in restored.runs.values() if item.idea == "budget")
        assert run.tokens_used == 20_000
        assert all(row.get("status") != "open" for row in run.artifacts.get("budget_reservations") or [])
    finally:
        await restored.close()

    again = _bench(tmp_path, ScriptedProvider([]))
    try:
        run = next(item for item in again.runs.values() if item.idea == "budget")
        assert run.tokens_used == 20_000
    finally:
        await again.close()


async def test_ledger_write_failure_blocks_the_next_model_call(tmp_path, monkeypatch):
    provider = ScriptedProvider([
        {"text": "one", "tokens_in": 42, "tokens_out": 0},
        {"text": "two", "tokens_in": 30, "tokens_out": 0},
    ])
    bench = _bench(tmp_path, provider)
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 1_000_000
        original = bench._append_budget_ledger
        writes = {"count": 0}

        def flaky(run_, row):
            writes["count"] += 1
            raise OSError("disk full")

        monkeypatch.setattr(bench, "_append_budget_ledger", flaky)
        with pytest.raises(BudgetAccountingUnavailable):
            with bench._usage_scope(run):
                await bench.gateway.complete("flagship", [{"role": "user", "content": "first"}])
        assert run.artifacts.get("budget_ledger_failed") is True
        settlements = run.artifacts.get("budget_pending_settlements") or {}
        assert [int(row.get("amount") or 0) for row in settlements.values()] == [42]
        snapshot = json.loads((bench.run_directory(run) / "snapshot.json").read_text(encoding="utf-8"))
        on_disk = (snapshot.get("artifacts") or {}).get("budget_pending_settlements") or {}
        assert [int(row.get("amount") or 0) for row in on_disk.values()] == [42]
        monkeypatch.setattr(bench, "_append_budget_ledger", original)
        with pytest.raises(BudgetAccountingUnavailable):
            with bench._usage_scope(run):
                await bench.gateway.complete("flagship", [{"role": "user", "content": "second"}])
        assert len(provider.calls) == 1
        assert bench.gateway.stats["calls"] == 1
    finally:
        await bench.close()


async def test_pending_settlement_survives_restart_with_its_real_amount(tmp_path, monkeypatch):
    provider = ScriptedProvider([{"text": "one", "tokens_in": 42_000, "tokens_out": 0}])
    bench = _bench(tmp_path, provider)
    run = bench.create_run(bench.create_project("budget")["id"], "budget")
    run.limits["orchestrator"]["run_token_budget"] = 100_000

    def broken(_run, _row):
        raise OSError("disk full")

    monkeypatch.setattr(bench, "_append_budget_ledger", broken)
    with pytest.raises(BudgetAccountingUnavailable):
        with bench._usage_scope(run):
            await bench.gateway.complete("flagship", [{"role": "user", "content": "first"}])
    await bench.close()

    restored = _bench(tmp_path, ScriptedProvider([]))
    try:
        run = next(item for item in restored.runs.values() if item.idea == "budget")
        assert run.tokens_used == 42_000
        assert run.artifacts.get("budget_ledger_failed") is None
        assert not run.artifacts.get("budget_pending_settlements")
        rows = run.artifacts.get("budget_reservations") or []
        assert all(row.get("status") != "open" for row in rows)
        assert any(int(row.get("actual") or 0) == 42_000 for row in rows)
    finally:
        await restored.close()


async def test_concurrent_settlement_failures_keep_every_pending_amount(tmp_path, monkeypatch):
    from app.llm.types import LLMResult

    class SlowProvider:
        def __init__(self):
            self.calls = []

        async def complete(self, slot, messages, **kwargs):
            self.calls.append(messages)
            await asyncio.sleep(0.05)
            amount = 42_000 if "a" == str(messages[-1].get("content") or "") else 32_000
            return LLMResult(text="ok", tokens_in=amount, usage_reported=True)

        async def embed(self, texts):
            return [[0.0] for _ in texts]

    provider = SlowProvider()
    bench = _bench(tmp_path, provider)
    run = bench.create_run(bench.create_project("budget")["id"], "budget")
    run.limits["orchestrator"]["run_token_budget"] = 1_000_000

    def broken(_run, _row):
        raise OSError("disk full")

    monkeypatch.setattr(bench, "_append_budget_ledger", broken)
    with bench._usage_scope(run):
        results = await asyncio.gather(
            bench.gateway.complete("flagship", [{"role": "user", "content": "a"}]),
            bench.gateway.complete("flagship", [{"role": "user", "content": "b"}]),
            return_exceptions=True,
        )
    assert all(isinstance(item, BudgetAccountingUnavailable) for item in results)
    assert len(run.artifacts.get("budget_pending_settlements") or {}) == 2
    await bench.close()

    restored = _bench(tmp_path, ScriptedProvider([]))
    try:
        run = next(item for item in restored.runs.values() if item.idea == "budget")
        assert run.tokens_used == 74_000
        actuals = sorted(int(row.get("actual") or 0) for row in run.artifacts.get("budget_reservations") or [])
        assert actuals == [32_000, 42_000]
    finally:
        await restored.close()


async def test_local_validation_failure_spends_nothing(tmp_path):
    provider = ScriptedProvider([{"text": "never sent"}])
    bench = _bench(tmp_path, provider)
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 1_000_000
        messages = [{
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "call-1", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}],
        }]
        tools = [{"type": "function", "function": {"name": "write_file", "parameters": {"type": "object"}}}]
        with bench._usage_scope(run):
            with pytest.raises(Exception):  # noqa: B017 - gateway wraps the local error after fallback
                await bench.gateway.complete("flagship", messages, tools=tools)
        assert run.tokens_used == 0
        assert not run.artifacts.get("budget_ledger")
        assert all(row.get("status") != "charged" for row in run.artifacts.get("budget_reservations") or [])
    finally:
        await bench.close()


async def test_success_without_usage_is_charged_as_unknown(tmp_path):
    provider = ScriptedProvider([
        {"text": "one"},
        {"text": "two", "tokens_in": 0, "tokens_out": 0},
    ])
    bench = _bench(tmp_path, provider)
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 1_000_000
        with bench._usage_scope(run):
            await bench.gateway.complete("flagship", [{"role": "user", "content": "one"}])
            await bench.gateway.complete("flagship", [{"role": "user", "content": "two"}])
        assert run.tokens_used == 20_000
        estimated = [row for row in run.artifacts.get("budget_ledger") or [] if row.get("basis") == "estimated"]
        assert [int(row.get("amount") or 0) for row in estimated] == [20_000]
        assert bench.budget(run)["estimated_tokens"] == 20_000
    finally:
        await bench.close()


async def test_embedding_is_blocked_when_the_run_budget_is_spent(tmp_path):
    class CountingProvider(ScriptedProvider):
        def __init__(self):
            super().__init__([])
            self.embed_calls = 0

        async def embed(self, texts):
            self.embed_calls += 1
            return [[0.0] for _ in texts]

    provider = CountingProvider()
    bench = _bench(tmp_path, provider)
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 100
        run.tokens_used = 100
        with pytest.raises(RunBudgetExhausted):
            await bench._gateway_for(run).embed(["x"])
        assert provider.embed_calls == 0
    finally:
        await bench.close()


async def test_embedding_uses_reported_usage_when_the_provider_returns_it(tmp_path):
    class UsageProvider(ScriptedProvider):
        async def embed_with_usage(self, texts):
            return [[0.0] for _ in texts], 500, 0, True

    bench = _bench(tmp_path, UsageProvider([]))
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        run.limits["orchestrator"]["run_token_budget"] = 1_000_000
        with bench._usage_scope(run):
            await bench.gateway.embed(["x"])
        assert run.tokens_used == 500
    finally:
        await bench.close()


async def _wait_until(predicate, timeout=60):
    for _ in range(int(timeout * 10)):
        if predicate():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("condition was not reached in time")


async def test_rework_diagnosis_does_not_call_the_model_when_the_run_budget_is_spent(tmp_path):
    from app.schemas.rework import ProblemCreate
    from app.workflow.rework.service import ReworkConflict, ReworkService
    from tests.e2e.test_project_automation import setup

    bench, run, _project, gate, provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "approve plan"})
        service = ReworkService(bench)
        reported = await service.report(run.id, ProblemCreate(
            kind="implementation_defect",
            detail="diagnosis must not spend a spent budget",
            task_code="T01",
            source_refs=[{"kind": "task", "id": "T01"}],
            evidence_refs=["file://evidence.log"],
            signature="budget-diagnosis-test",
        ), actor="owner")
        run.limits["orchestrator"]["run_token_budget"] = 100
        run.tokens_used = 100
        before = len(provider.calls)
        with pytest.raises(ReworkConflict):
            await service.diagnose_with_model(reported["problem"]["problem_id"], actor="owner")
        assert len(provider.calls) == before
        assert run.tokens_used == 100
    finally:
        await bench.close()


async def test_diagnosis_of_an_over_budget_task_is_bounded_by_the_run_budget_only(tmp_path):
    from app.llm.types import LLMResult
    from app.schemas.rework import ProblemCreate
    from app.workflow.rework.service import ReworkService
    from tests.e2e.test_project_automation import setup

    bench, run, _project, gate, provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "approve plan"})
        provider.queue = [LLMResult(
            text="diagnosed",
            parsed={
                "candidate_kind": "implementation_defect",
                "violations": ["F1"],
                "target_candidates": [{"kind": "task", "id": "T01"}],
                "facts": ["budget stopped the original strategy"],
                "unknowns": [],
                "suggested_route": "task_repair",
            },
            tokens_in=10,
            tokens_out=0,
            usage_reported=True,
        )]
        task = run.tasks["T01"]
        task["tokens_used"] = 3_000_000
        task["state"] = "needs_human"
        service = ReworkService(bench)
        reported = await service.report(run.id, ProblemCreate(
            kind="implementation_defect",
            detail="task hit its soft budget without progress",
            task_code="T01",
            source_refs=[{"kind": "task", "id": "T01"}],
            evidence_refs=["file://evidence.log"],
            signature="budget-diagnosis-over-task",
        ), actor="owner")
        diagnosed = await service.diagnose_with_model(reported["problem"]["problem_id"], actor="owner")
        assert diagnosed["model"]["used"] is True
        assert len(provider.calls) >= 1
        assert int(task.get("tokens_used") or 0) == 3_000_000
    finally:
        await bench.close()


async def test_verified_tests_extend_the_task_and_the_task_completes(tmp_path):
    from tests.e2e.test_project_automation import setup

    bench, run, _project, gate, provider = await setup(tmp_path)
    try:
        provider.queue[0] = {**provider.queue[0], "tokens_in": 40, "tokens_out": 0}
        provider.queue[1] = {**provider.queue[1], "tokens_in": 60, "tokens_out": 0}
        provider.queue[2] = {**provider.queue[2], "tokens_in": 5, "tokens_out": 0}
        run.limits["orchestrator"]["tokens_per_point"] = 50
        run_limit_before = int(run.limits["orchestrator"]["run_token_budget"])
        await bench.automation.start(
            run,
            gate_id=gate["id"],
            plan_hash=hash_artifact(run.artifacts["plan"]),
            expected_revision=run.revision,
        )
        await _wait_until(lambda: (bench.automation.state(run) or {}).get("status") == "completed")
        task = run.tasks["T01"]
        assert task["state"] == "done"
        extensions = [
            row for row in run.artifacts.get("task_budget_extensions") or []
            if row.get("task_code") == "T01" and row.get("actor") == "orchestrator"
        ]
        assert [int(row.get("additional_tokens") or 0) for row in extensions] == [25]
        assert bench.task_token_limit(run, task) == 125
        assert int(run.limits["orchestrator"]["run_token_budget"]) == run_limit_before
        review_calls = [call for call in provider.calls if call.get("role") == "code_reviewer"]
        assert len(review_calls) == 1
    finally:
        await bench.close()


async def test_task_over_its_200_cap_stops_before_the_second_coding_call(tmp_path):
    from tests.e2e.test_project_automation import setup

    bench, run, _project, gate, provider = await setup(tmp_path)
    try:
        provider.queue[0] = {**provider.queue[0], "tokens_in": 201, "tokens_out": 0}
        provider.queue[1] = {**provider.queue[1], "tokens_in": 50, "tokens_out": 0}
        provider.queue[2] = {**provider.queue[2], "tokens_in": 30, "tokens_out": 0}
        run.limits["orchestrator"]["tokens_per_point"] = 50
        await bench.automation.start(
            run,
            gate_id=gate["id"],
            plan_hash=hash_artifact(run.artifacts["plan"]),
            expected_revision=run.revision,
        )
        await _wait_until(lambda: (bench.automation.state(run) or {}).get("status") in {"blocked", "interrupted", "waiting_decision", "completed"})
        task = run.tasks["T01"]
        coder_calls = [call for call in provider.calls if call.get("role") == "coder"]
        assert len(coder_calls) == 1
        assert task["state"] != "done"
        assert int(task.get("tokens_used") or 0) == 201
        assert [int(row.get("amount") or 0) for row in run.artifacts.get("budget_ledger") or [] if row.get("task_code") == "T01"] == [201]
    finally:
        await bench.close()


async def test_last_review_crossing_ceiling_does_not_merge(tmp_path):
    from tests.e2e.test_project_automation import finish, setup

    bench, run, _, gate, provider = await setup(tmp_path)
    try:
        for response, amount in zip(provider.queue[:3], (40, 60, 110), strict=True):
            response.update(tokens_in=amount, tokens_out=0)
        run.limits["orchestrator"]["tokens_per_point"] = 50
        await bench.automation.start(
            run, gate_id=gate["id"], plan_hash=hash_artifact(run.artifacts["plan"]), expected_revision=run.revision,
        )
        state = await finish(bench, run)
        task = run.tasks["T01"]
        assert state["status"] != "completed"
        assert task["tokens_used"] == 210 and task["budget_strategy_closed"]
        assert task["state"] == "needs_human"
        assert task["repair_rounds"] == 0 and not task["signatures"]
        assert (bench.run_directory(run) / "wt/T01/server.js").exists()
        assert not (bench.run_directory(run) / "repo/server.js").exists()
    finally:
        await bench.close()


@pytest.mark.parametrize("status", [200, 429])
async def test_sdk_partial_generation_and_explicit_rate_limit_have_distinct_costs(tmp_path, status):
    import httpx
    from openai import AsyncOpenAI

    from app.errors import AgentOutputError
    from app.llm.providers import DashScopeProvider

    requests = []

    def respond(request):
        requests.append(request)
        if status == 429:
            return httpx.Response(429, json={"error": {"message": "rate limit exceeded"}})
        chunk = {
            "id": "id", "object": "chat.completion.chunk", "created": 1, "model": "test",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": "hello"}}],
        }
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text=f"data: {json.dumps(chunk)}\n\ndata: {{bad\n\n")

    provider = DashScopeProvider(load_models())
    provider._client = AsyncOpenAI(api_key="mock", max_retries=0,
                                   http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    bench = _bench(tmp_path, provider)
    try:
        run = bench.create_run(bench.create_project("budget")["id"], "budget")
        with pytest.raises(AgentOutputError):
            await bench._gateway_for(run).complete("design_author", [])
        if status == 429:
            assert len(requests) == 3
            assert run.tokens_used == 0
            assert all(row["status"] == "released" for row in run.artifacts["budget_reservations"])
        else:
            assert len(requests) == 1
            assert run.tokens_used == bench.budget(run)["estimated_tokens"] == 20_000
    finally:
        await provider._client.close()
        await bench.close()


async def test_same_revision_cannot_start_concurrent_or_repeat_failed_diagnosis(tmp_path):
    from app.llm.types import LLMResult
    from app.schemas.rework import ProblemCreate
    from app.workflow.rework.service import ReworkConflict, ReworkInvalid, ReworkService
    from tests.e2e.test_project_automation import setup

    bench, run, _, gate, provider = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "approve"})
        service = ReworkService(bench)
        reported = await service.report(run.id, ProblemCreate(
            kind="implementation_defect", detail="invalid output", task_code="T01",
            source_refs=[{"kind": "task", "id": "T01"}], evidence_refs=["test.log"], signature="test",
        ), actor="owner")
        problem_id = reported["problem"]["problem_id"]
        provider.queue = [LLMResult(text="bad", tokens_in=123, usage_reported=True) for _ in range(8)]
        results = await asyncio.gather(*(
            service.diagnose_with_model(problem_id, actor="owner") for _ in range(2)
        ), return_exceptions=True)
        assert any(isinstance(item, ReworkConflict) for item in results)
        assert all(isinstance(item, (ReworkInvalid, ReworkConflict)) for item in results)
        assert run.tokens_used == 246
        with pytest.raises(ReworkConflict):
            await service.diagnose_with_model(problem_id, actor="owner")
        assert run.tokens_used == 246
        snapshot = json.loads((bench.run_directory(run) / "snapshot.json").read_text())
        window = next(iter(snapshot["artifacts"]["diagnosis_budget"].values()))
        assert len(window["call_ids"]) == 2 and window["tokens_used"] == 246
    finally:
        await bench.close()


async def test_materialization_preserves_failure_history_and_closed_split_parent(tmp_path):
    from app.workflow.budget.service import TaskBudgetService
    from tests.e2e.test_project_automation import setup

    bench, run, _, gate, _ = await setup(tmp_path)
    try:
        await bench.resolve_gate(run, gate["id"], "approve", {"reason": "approve"})
        run.tokens_used = 6_000_000
        run.tasks["T01"].update(state="needs_human", tokens_used=run.tokens_used, repair_rounds=3, signatures=["s", "s"])
        plan = run.artifacts["plan"]
        card = plan["tasks"][0]
        card["code"] = "T02"
        bench._materialize_tasks(run)
        assert run.tasks["T02"]["signatures"] == ["s", "s"]
        assert run.tasks["T02"]["repair_rounds"] == 3
        plan["tasks"] = [
            dict(card, code="T03", parent="T02", write_set=card["write_set"][:1]),
            dict(card, code="T04", write_set=card["write_set"][1:]),
        ]
        bench._materialize_tasks(run)
        for code in ("T03", "T04"):
            child = run.tasks[code]
            assert child["lineage_id"] == "T01" and child["tokens_used"] == 0
            assert child["repair_rounds"] == 3 and child["signatures"] == ["s", "s"]
            assert TaskBudgetService(bench).evaluate(run, child).reason_code == "strategy_closed"
        assert run.tokens_used == 6_000_000
    finally:
        await bench.close()


async def test_temporary_reservation_shortage_waits_then_recovers_without_failing_the_task(tmp_path):
    from tests.e2e.test_project_automation import setup

    bench, run, _project, gate, provider = await setup(tmp_path)
    try:
        original = provider.complete
        filled = {"done": False}

        async def fill_on_first_coder_call(slot, messages, **kwargs):
            if kwargs.get("role") == "coder" and not filled["done"]:
                filled["done"] = True
                try_reserve(
                    run.artifacts,
                    limit=int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0),
                    used=int(run.tokens_used or 0),
                    amount=10**12,
                    task_code="OTHER",
                    reservation_id="test-held",
                )
            return await original(slot, messages, **kwargs)

        provider.complete = fill_on_first_coder_call

        async def release_later():
            for _ in range(600):
                if any(row.get("id") == "test-held" and row.get("status") == "open" for row in run.artifacts.get("budget_reservations") or []):
                    break
                await asyncio.sleep(0.1)
            await asyncio.sleep(1.0)
            settle(run.artifacts, "test-held", 0, "completed")

        releaser = asyncio.create_task(release_later())
        await bench.automation.start(
            run,
            gate_id=gate["id"],
            plan_hash=hash_artifact(run.artifacts["plan"]),
            expected_revision=run.revision,
        )
        await _wait_until(lambda: (bench.automation.state(run) or {}).get("status") == "completed")
        await releaser
        task = run.tasks["T01"]
        assert task["state"] == "done"
        assert run.paused is False
        assert task.get("signatures") == []
        coder_calls = [call for call in provider.calls if call.get("role") == "coder"]
        assert len(coder_calls) >= 2
    finally:
        await bench.close()
