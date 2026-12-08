from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.tools.command_policy import classify


def _card(**kwargs) -> TaskCard:
    data = {
        "code": "T-01",
        "title": "t",
        "kind": "impl",
        "module": "M1",
        "sources": ["F1"],
        "description": "d",
        "write_set": ["tests/test_feature.py"],
        "outputs": ["tests/test_feature.py"],
        "acceptance": [AcceptanceCheck(cmd=["python", "-m", "pytest", "-q"], pass_criteria="ok", from_criterion="F1")],
        "depends_on": [],
        "points": 2,
        "priority": "P0",
        "role": "coder",
        "budget": Budget(),
    }
    data.update(kwargs)
    return TaskCard.model_validate(data)


def _bench(tmp_path: Path, queue: list) -> tuple[Workbench, ScriptedProvider]:
    provider = ScriptedProvider(queue)
    bench = Workbench(
        Gateway(load_models(), provider),
        RoleRegistry(load_roles()),
        tmp_path,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
    )
    return bench, provider


def _ready_run(bench: Workbench, card: TaskCard):
    project = bench.create_project("exec")
    run = bench.create_run(project["id"], "idea")
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    run.artifacts["spec"] = {
        "features": [
            {
                "code": "F1",
                "kind": "功能",
                "title": "t",
                "scenario": "S1",
                "priority": "P0",
                "impact": "x",
                "acceptance": ["a"],
                "manual": [False],
                "sources": ["初步做法"],
            }
        ],
        "nonfunc": [],
        "scenarios": [{"code": "S1"}],
        "chapters": [],
    }
    bench._materialize_tasks(run)
    run.tasks[card.code]["state"] = "ready"
    return run


def _install_then_done() -> list[dict]:
    return [
        {"tool_calls": [{"name": "run_command", "arguments": {"cmd": ["npm", "install"]}}]},
        {"done": True, "summary": "装完了", "files": []},
        {"done": True, "summary": "仍然没写文件", "files": []},
    ]


def _patch_exec(monkeypatch) -> list[tuple]:
    calls: list[tuple] = []

    async def fake_exec(*args, **_kwargs):
        calls.append(args)

        class Proc:
            returncode = 0
            pid = 1

            def kill(self) -> None:
                return None

            async def wait(self) -> int:
                return 0

            async def communicate(self):
                return b"ok", None

        return Proc()

    monkeypatch.setattr("app.tools.sandbox.asyncio.create_subprocess_exec", fake_exec)
    return calls


async def _wait_pending(bench: Workbench, run_id: str):
    for _ in range(100):
        pending = bench.permissions.pending(run_id)
        if pending:
            return pending[0]
        await asyncio.sleep(0.02)
    raise AssertionError("expected a pending permission")


def _npm_calls(calls: list[tuple]) -> list[tuple]:
    return [item for item in calls if item and item[0] == "npm"]


@pytest.mark.asyncio
async def test_confirm_waits_until_allow_once(tmp_path: Path, monkeypatch) -> None:
    calls = _patch_exec(monkeypatch)
    bench, _provider = _bench(tmp_path, _install_then_done())
    run = _ready_run(bench, _card())
    task = asyncio.create_task(bench.execute_task(run, "T-01"))
    pending = await _wait_pending(bench, run.id)
    assert _npm_calls(calls) == []
    bench.permissions.resolve(run.id, pending.id, "allow_once")
    await asyncio.wait_for(task, 5)
    assert len(_npm_calls(calls)) == 1
    await bench.close()


@pytest.mark.asyncio
async def test_full_mode_runs_without_prompt_and_records_decision(tmp_path: Path, monkeypatch) -> None:
    calls = _patch_exec(monkeypatch)
    bench, _provider = _bench(tmp_path, _install_then_done())
    run = _ready_run(bench, _card())
    bench.set_project_autonomy(run.project_id, "full")
    await asyncio.wait_for(bench.execute_task(run, "T-01"), 5)
    assert bench.permissions.pending(run.id) == []
    assert len(_npm_calls(calls)) == 1
    assert any(
        event["kind"] == "permission.decided" and event["payload"].get("decision") == "allow" for event in run.events
    )
    await bench.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["confirm", "full"])
async def test_tier_c_is_denied_in_both_modes(tmp_path: Path, monkeypatch, mode: str) -> None:
    calls = _patch_exec(monkeypatch)
    bench, provider = _bench(
        tmp_path,
        [
            {"tool_calls": [{"name": "run_command", "arguments": {"cmd": ["node", "-e", "1"]}}]},
            {"done": True, "summary": "停了", "files": []},
            {"done": True, "summary": "还是停了", "files": []},
        ],
    )
    run = _ready_run(bench, _card())
    if mode == "full":
        bench.set_project_autonomy(run.project_id, "full")
    await asyncio.wait_for(bench.execute_task(run, "T-01"), 5)
    assert bench.permissions.pending(run.id) == []
    assert not any(item and item[0] == "node" for item in calls)
    assert any("denied" in str(call["messages"]) for call in provider.calls)
    await bench.close()


@pytest.mark.asyncio
async def test_automation_lease_allows_b_without_changing_project_mode(tmp_path: Path, monkeypatch) -> None:
    bench, _provider = _bench(tmp_path, _install_then_done())
    run = _ready_run(bench, _card())
    monkeypatch.setattr(bench.automation, "authorized", lambda current, expected=run: current is expected)
    ask = bench._command_permission(run, "T-01")
    verdict = classify(["npm", "install"], workspace=tmp_path)
    assert await ask(["npm", "install"], verdict) is True
    assert bench.permissions.pending(run.id) == []
    assert bench.project_autonomy(run.project_id) == "confirm"
    assert any(
        event["kind"] == "permission.decided"
        and event["payload"].get("source") == "automation_lease"
        and event["payload"].get("decision") == "allow"
        and event["payload"].get("mode") == "confirm"
        for event in run.events
    )
    await bench.close()


@pytest.mark.asyncio
async def test_automation_lease_still_denies_tier_c(tmp_path: Path, monkeypatch) -> None:
    bench, _provider = _bench(tmp_path, _install_then_done())
    run = _ready_run(bench, _card())
    monkeypatch.setattr(bench.automation, "authorized", lambda current, expected=run: current is expected)
    ask = bench._command_permission(run, "T-01")
    verdict = classify(["node", "-e", "1"], workspace=tmp_path)
    assert await ask(["node", "-e", "1"], verdict) is False
    assert bench.permissions.pending(run.id) == []
    await bench.close()


@pytest.mark.asyncio
async def test_terminate_unblocks_pending_permission(tmp_path: Path, monkeypatch) -> None:
    _patch_exec(monkeypatch)
    bench, _provider = _bench(tmp_path, _install_then_done())
    run = _ready_run(bench, _card())
    task = asyncio.create_task(bench.execute_task(run, "T-01"))
    await _wait_pending(bench, run.id)
    bench.set_run_control(run, "terminate", confirm=True)
    await asyncio.wait_for(task, 5)
    await bench.close()


@pytest.mark.asyncio
async def test_permission_timeout_denies_the_command(tmp_path: Path, monkeypatch) -> None:
    calls = _patch_exec(monkeypatch)
    bench, provider = _bench(tmp_path, _install_then_done())
    bench.permissions.timeout_s = 0.1
    run = _ready_run(bench, _card())
    await asyncio.wait_for(bench.execute_task(run, "T-01"), 5)
    assert _npm_calls(calls) == []
    assert any("需要用户同意" in str(call["messages"]) for call in provider.calls)
    await bench.close()
