from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry, run_tool_agent
from app.agents.stuck import StuckDetector
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.settings import load_models, load_roles
from app.tools.taskset import TaskToolset


def test_write_set_mismatch_on_same_path_or_three_denials() -> None:
    detector = StuckDetector()
    denied = {"ok": False, "denied": True, "denied_kind": "write_set", "path": "pages/home.tsx", "error": "写集外"}
    assert detector.observe_tool("write_file", {"path": "pages/home.tsx", "content": "a"}, denied) is None
    signal = detector.observe_tool("write_file", {"path": "pages/home.tsx", "content": "b"}, denied)
    assert signal is not None
    assert signal.kind == "write_set_mismatch"
    assert signal.denied_paths == ["pages/home.tsx"]

    other = StuckDetector()
    for path in ("a.py", "b.py", "c.py"):
        signal = other.observe_tool(
            "write_file",
            {"path": path, "content": "x"},
            {"ok": False, "denied": True, "denied_kind": "write_set", "path": path, "error": "写集外"},
        )
    assert signal is not None
    assert signal.kind == "write_set_mismatch"
    assert signal.denied_paths == ["a.py", "b.py", "c.py"]


def test_command_denied_loop_requires_three_and_no_successful_write() -> None:
    denied = {"ok": False, "denied": True, "denied_kind": "command", "error": "命令不在白名单"}
    detector = StuckDetector()
    assert detector.observe_tool("run_command", {"cmd": ["curl"]}, denied) is None
    assert detector.observe_tool("run_command", {"cmd": ["wget"]}, denied) is None
    signal = detector.observe_tool("run_command", {"cmd": ["bash"]}, denied)
    assert signal is not None
    assert signal.kind == "command_denied_loop"

    wrote = StuckDetector()
    assert wrote.observe_tool("write_file", {"path": "a.py", "content": "1"}, {"ok": True, "path": "a.py"}) is None
    for cmd in (["curl"], ["wget"], ["bash"]):
        signal = wrote.observe_tool("run_command", {"cmd": cmd}, denied)
    assert signal is None


def test_repeat_call_loop_on_three_identical_calls() -> None:
    detector = StuckDetector()
    args = {"path": "a.py"}
    output = "print(1)\n"
    assert detector.observe_tool("read_file", args, output) is None
    assert detector.observe_tool("read_file", args, output) is None
    signal = detector.observe_tool("read_file", args, output)
    assert signal is not None
    assert signal.kind == "repeat_call_loop"


def test_no_progress_error_loop_and_edit_rerun_is_not_stuck() -> None:
    failure = {"exit_code": 1, "output": "AssertionError: same boom"}
    detector = StuckDetector()
    assert detector.observe_tool("run_command", {"cmd": ["pytest", "a"]}, failure) is None
    assert detector.observe_tool("run_command", {"cmd": ["pytest", "b"]}, failure) is None
    signal = detector.observe_tool("run_command", {"cmd": ["pytest", "c"]}, failure)
    assert signal is not None
    assert signal.kind == "no_progress_error_loop"

    healthy = StuckDetector()
    assert healthy.observe_tool("write_file", {"path": "a.py", "content": "v1"}, {"ok": True}) is None
    assert healthy.observe_tool("run_command", {"cmd": ["pytest"]}, failure) is None
    assert healthy.observe_tool("write_file", {"path": "a.py", "content": "v2"}, {"ok": True}) is None
    assert healthy.observe_tool("run_command", {"cmd": ["pytest"]}, {"exit_code": 1, "output": "AssertionError: other"}) is None
    assert healthy.observe_tool("write_file", {"path": "a.py", "content": "v3"}, {"ok": True}) is None
    assert healthy.observe_tool("run_command", {"cmd": ["pytest"]}, {"exit_code": 0, "output": "passed"}) is None


@pytest.mark.asyncio
async def test_run_tool_agent_stops_when_write_set_is_rejected_twice(tmp_path: Path) -> None:
    provider = ScriptedProvider([
        {"tool_calls": [{"name": "write_file", "arguments": {"path": "missing.py", "content": "x"}}]},
        {"tool_calls": [{"name": "write_file", "arguments": {"path": "missing.py", "content": "y"}}]},
        {"done": True, "summary": "should not be consumed"},
    ])
    tools = TaskToolset(tmp_path, ["ok.py"], whitelist=["pytest"], timeout=5, env_allow=["PATH"], truncate=100)
    result = await run_tool_agent(
        "coder",
        {"task_card": {"code": "T-01"}},
        tools,
        registry=RoleRegistry(load_roles()),
        gateway=Gateway(load_models(), provider),
        max_steps=6,
    )
    assert result["done"] is False
    assert result["stuck"] is True
    assert result["stuck_kind"] == "write_set_mismatch"
    assert result["denied_paths"] == ["missing.py"]
    assert tools.denied_events[0]["kind"] == "write_set"
    assert tools.denied_events[0]["path"] == "missing.py"
    assert provider.queue and provider.queue[0]["done"] is True
