"""Coder, reviewer, and optimizer stay in one task until real files exist."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry, run_tool_agent
from app.tools.reviewset import ReadOnlyToolset
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.tools.taskset import TaskToolset
from tests.e2e.test_must_fixes import _bench, _card, _passing_write, _ready_run


def test_identical_peer_calls_still_trip_the_stuck_detector() -> None:
    from app.agents.stuck import StuckDetector

    detector = StuckDetector()
    args = {"target": "W1-01", "question": "路径？"}
    assert detector.observe_tool("ask_peer", args, {"ok": True, "answer": "index.html"}) is None
    assert detector.observe_tool("ask_peer", {"target": "W1-02", "question": "别的"}, {"ok": True}) is None
    detector = StuckDetector()
    assert detector.observe_tool("request_peer_fix", args, {"ok": True}) is None
    assert detector.observe_tool("request_peer_fix", args, {"ok": True}) is None
    signal = detector.observe_tool("request_peer_fix", args, {"ok": True})
    assert signal is not None
    assert signal.kind == "repeat_call_loop"


@pytest.mark.asyncio
async def test_git_diff_cannot_write_through_output_option(tmp_path: Path) -> None:
    target = tmp_path / "pwned.txt"
    tool = ReadOnlyToolset(tmp_path)
    result = await tool.execute("git_diff", {"base_ref": f"--output={target}"})
    assert isinstance(result, dict)
    assert result.get("error")
    assert not target.exists()
    spaced = await tool.execute("git_diff", {"base_ref": f"HEAD --output={target}"})
    assert isinstance(spaced, dict)
    assert spaced.get("error")
    assert not target.exists()


@pytest.mark.asyncio
async def test_done_waits_for_an_inbox_message_that_arrived_during_the_call(tmp_path: Path) -> None:
    pulls = {"n": 0}

    async def pull() -> list[str]:
        pulls["n"] += 1
        if pulls["n"] == 2:
            return ["W2-01: 下游需要你补上 title"]
        return []

    provider = ScriptedProvider(
        [
            {"done": True, "summary": "还没看到下游", "files": ["a.py"]},
            {"tool_calls": [{"name": "write_file", "arguments": {"path": "a.py", "content": "TITLE = 'Hello'\n"}}]},
            {"done": True, "summary": "补上了", "files": ["a.py"]},
        ]
    )
    tools = TaskToolset(tmp_path, ["a.py"], whitelist=["pytest"], timeout=5, env_allow=["PATH"], truncate=200)
    result = await run_tool_agent(
        "coder",
        {"task_card": {"code": "T-01"}},
        tools,
        registry=RoleRegistry(load_roles()),
        gateway=Gateway(load_models(), provider),
        max_steps=6,
        pull_messages=pull,
    )
    assert result["done"] is True
    assert "TITLE" in (tmp_path / "a.py").read_text(encoding="utf-8")
    blob = "\n".join(str(call.get("messages")) for call in provider.calls)
    assert "下游需要你补上 title" in blob
    assert pulls["n"] >= 2


@pytest.mark.asyncio
async def test_string_false_does_not_enable_auto_skip(tmp_path: Path) -> None:
    bench, _provider = _bench(tmp_path, [])
    run = _ready_run(bench, _card())
    run.limits["orchestrator"]["allow_auto_skip"] = "false"
    assert bench._allow_auto_skip(run) is False
    bench.patch_limits(run, {"orchestrator": {"allow_auto_skip": "false"}})
    assert run.limits["orchestrator"]["allow_auto_skip"] is False
    bench.patch_limits(run, {"orchestrator": {"allow_auto_skip": "true"}})
    assert bench._allow_auto_skip(run) is True
    await bench.close()


@pytest.mark.asyncio
async def test_done_without_files_bounces_inside_the_live_session(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [
            {"done": True, "summary": "声称完成但没有写文件", "files": []},
            {"tool_calls": [{"name": "write_file", "arguments": {"path": "a.py", "content": "VALUE = 1\n"}}]},
            {"done": True, "summary": "写好了", "files": ["a.py"]},
        ]
    )
    tools = TaskToolset(tmp_path, ["a.py"], whitelist=["pytest"], timeout=5, env_allow=["PATH"], truncate=200)

    def gap() -> str | None:
        if tools.written or (tmp_path / "a.py").exists():
            return None
        return "工作区还没有文件改动。请用 write_file 写出最小实现后再声明 done。"

    result = await run_tool_agent(
        "coder",
        {"task_card": {"code": "T-01"}},
        tools,
        registry=RoleRegistry(load_roles()),
        gateway=Gateway(load_models(), provider),
        max_steps=6,
        require_output_check=gap,
    )
    assert result["done"] is True
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    blob = "\n".join(str(call.get("messages")) for call in provider.calls)
    assert "请用 write_file" in blob
    assert len(provider.calls) == 3


@pytest.mark.asyncio
async def test_review_request_is_preserved_and_the_coder_fixes_it(tmp_path: Path) -> None:
    message = "请补上 title 元素，内容为 Hello"
    bench, _provider = _bench(
        tmp_path,
        [
            _passing_write("tests/test_feature.py", "def test_feature():\n    assert 'Hello' in open('tests/test_feature.py', encoding='utf-8').read()\n"),
            {"done": True, "summary": "初稿", "files": ["tests/test_feature.py"]},
            {"tool_calls": [{"name": "request_changes", "arguments": {"message": message, "issues": [{"text": message, "path": "tests/test_feature.py"}]}}]},
            _passing_write("tests/test_feature.py", "TITLE = 'Hello'\n\ndef test_feature():\n    assert 'Hello' in open('tests/test_feature.py', encoding='utf-8').read()\n"),
            {"done": True, "summary": "按评审改完", "files": ["tests/test_feature.py"]},
            {"tool_calls": [{"name": "approve_review", "arguments": {"summary": "验收通过，title 已补上"}}]},
        ],
    )
    run = _ready_run(bench, _card())
    result = await bench.execute_task(run, "T-01")
    task = run.tasks["T-01"]
    assert task["state"] == "done", (result, task.get("last_error"))
    assert "T-01" not in run.skip_continue
    merged = (bench.run_directory(run) / "repo" / "tests" / "test_feature.py").read_text(encoding="utf-8")
    assert "TITLE = 'Hello'" in merged
    notes = run.artifacts.get("team_messages") or []
    assert any(message in str(item.get("content") or "") for item in notes)
    coder_blob = str(task.get("coder_messages") or "")
    assert message in coder_blob
    await bench.close()


@pytest.mark.asyncio
async def test_optimizer_takes_over_when_the_coder_never_writes(tmp_path: Path) -> None:
    bench, provider = _bench(
        tmp_path,
        [
            {"done": True, "summary": "空", "files": []},
            {"done": True, "summary": "还是空", "files": []},
            {"done": True, "summary": "第三次仍空", "files": []},
            _passing_write(),
            {"done": True, "summary": "优化器补上测试", "files": ["tests/test_feature.py"]},
            {"verdict": "pass", "issues": []},
        ],
    )
    run = _ready_run(bench, _card())
    result = await bench.execute_task(run, "T-01")
    task = run.tasks["T-01"]
    assert task["state"] == "done", (result, task.get("state"), task.get("last_error"), provider.calls)
    assert "T-01" not in run.skip_continue
    assert task["state"] != "skipped"
    assert any(event["kind"] == "task.optimizer_assigned" for event in run.events)
    assert (bench.run_directory(run) / "repo" / "tests" / "test_feature.py").is_file()
    await bench.close()


@pytest.mark.asyncio
async def test_unstructured_review_does_not_skip_passing_work(tmp_path: Path) -> None:
    raw = "这不是合法的评审 JSON <<<"
    bench, _provider = _bench(
        tmp_path,
        [
            _passing_write(),
            {"done": True, "summary": "写好了", "files": ["tests/test_feature.py"]},
            raw,
            "仍然不是 JSON ###",
        ],
    )
    run = _ready_run(bench, _card())
    result = await bench.execute_task(run, "T-01")
    task = run.tasks["T-01"]
    assert task["state"] == "done", result
    assert "T-01" not in run.skip_continue
    assert not any(event["kind"] == "human_skip" for event in run.events)
    notes = run.artifacts.get("team_messages") or []
    assert any(raw in str(item.get("content") or "") for item in notes)
    await bench.close()


@pytest.mark.asyncio
async def test_single_bot_optimizer_reuses_the_frozen_pin(tmp_path: Path) -> None:
    from app.bots.registry import BotRegistry
    from app.bots.snapshot import freeze_bot_pins
    from app.execution.baseline import hash_artifact
    from app.projects.membership import MembershipCreate, MembershipService
    from app.schemas.bot import BotCreate
    from app.workflow.automation import _DRIVER

    bench, _provider = _bench(
        tmp_path,
        [
            {"done": True, "summary": "空", "files": []},
            {"done": True, "summary": "还是空", "files": []},
            {"done": True, "summary": "第三次仍空", "files": []},
            _passing_write(),
            {"done": True, "summary": "同一个 Bot 优化补齐", "files": ["tests/test_feature.py"]},
            {"verdict": "pass", "issues": []},
        ],
    )
    run = _ready_run(bench, _card())
    async with bench.db_session() as session:
        bot = await BotRegistry(session).create(
            BotCreate(
                display_name="Solo Dev",
                role_template="developer",
                provider_ref="dashscope",
                model="solo-model",
                slot="coder",
                secret_ref="DASHSCOPE_API_KEY",
            )
        )
        await MembershipService(session).add(
            run.project_id,
            MembershipCreate(bot_id=bot.bot_id, role_in_project="coder", is_leader=True),
        )
        await session.commit()
        bot_id = bot.bot_id
    bench.gateway.data_dir = tmp_path
    await freeze_bot_pins(run.id, [bot_id], db_path=bench.db_path)
    run.tasks["T-01"]["assignment"] = {"assignee_bot_id": bot_id, "assignee_name": "Solo Dev"}
    run.artifacts["automation"] = {"status": "executing", "error": "", "services": []}
    bench.automation.leases[run.id] = {
        "deadline": 10**12,
        "project_id": run.project_id,
        "plan_hash": hash_artifact(run.artifacts.get("plan") or {}),
        "baselines": dict(run.approved_baseline_hashes),
        "task_codes": set(run.tasks),
        "cards": {code: hash_artifact(task["card"]) for code, task in run.tasks.items()},
    }

    async def _noop(*_args, **_kwargs):
        return None

    bench.prepare_automation_environment = _noop  # type: ignore[method-assign]
    token = _DRIVER.set(run.id)
    try:
        result = await bench.execute_task(run, "T-01")
    finally:
        _DRIVER.reset(token)
    task = run.tasks["T-01"]
    assert task["state"] == "done", (result, task.get("last_error"))
    assigned = [event for event in run.events if event["kind"] == "task.optimizer_assigned"]
    assert assigned and assigned[-1]["payload"].get("same_bot_fallback") is True
    assert assigned[-1]["payload"].get("optimizer_bot_id") == bot_id
    await bench.close()
