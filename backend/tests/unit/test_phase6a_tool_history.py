"""Phase 6A A4: bounded tool history/output, segmented reads, read-only roles."""
from __future__ import annotations

import asyncio
import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agents.runtime import RoleRegistry, run_tool_agent
from app.agents.tool_history import (
    SUMMARY_PREFIX,
    TOOL_HISTORY_MAX_CHARS,
    compact_tool_history,
    total_message_chars,
)
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.settings import load_models, load_roles
from app.tools.sandbox import _truncate_command_failure, run_command, truncate_output
from app.tools.taskset import TaskToolset


class _CapturingProvider(ScriptedProvider):
    def __init__(self, queue=None) -> None:
        super().__init__(queue)
        self.request_chars: list[int] = []

    async def complete(self, slot, messages, **kwargs):
        # Capture outbound request size before the agent may mutate messages.
        self.request_chars.append(len(json.dumps(messages, ensure_ascii=False)))
        return await super().complete(slot, messages, **kwargs)


def _long_history_env(tmp_path: Path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)
    big = "契约-约束-XYZ\n" + ("0123456789abcdef" * 200)
    (root / "src" / "big.txt").write_text(big, encoding="utf-8")
    (root / "src" / "a.txt").write_text("wrong\n", encoding="utf-8")
    (root / "tests" / "a.test.cjs").write_text(
        "const fs=require('fs');const assert=require('assert');"
        "require('node:test')('content',()=>assert.equal("
        "fs.readFileSync('src/a.txt','utf8'),'fixed\\n','ASSERTION_UNIQUE_FAIL_42'));\n",
        encoding="utf-8",
    )
    queue = [
        {"tool_calls": [{"name": "run_command", "arguments": {
            "cmd": ["node", "--test", "tests/a.test.cjs"],
        }}], "tokens_in": 10, "tokens_out": 3},
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "src/a.txt", "content": "fixed\n",
        }}], "tokens_in": 10, "tokens_out": 3},
        {"tool_calls": [{"name": "run_command", "arguments": {
            "cmd": ["node", "--test", "tests/a.test.cjs"],
        }}], "tokens_in": 10, "tokens_out": 3},
    ]
    # One multi-tool turn plus many repeated large reads.
    queue.append({"tool_calls": [
        {"name": "read_file", "arguments": {"path": "src/big.txt"}},
        {"name": "list_dir", "arguments": {"path": "src"}},
    ], "tokens_in": 10, "tokens_out": 3})
    for _ in range(26):
        queue.append({"tool_calls": [
            {"name": "read_file", "arguments": {"path": "src/big.txt"}},
        ], "tokens_in": 10, "tokens_out": 3})
    queue.append({"done": True, "summary": "finished bounded history", "files": ["src/a.txt"]})
    assert len(queue) == 31
    inputs = {
        "task_card": {"code": "T-01", "description": "契约-约束-XYZ must stay visible"},
        "task_contract": {"summary": "契约-约束-XYZ approved contract"},
        "execution_policy": {"write_set": ["src", "tests"]},
    }
    return root, queue, inputs


async def _run_trajectory(tmp_path: Path, monkeypatch, *, compact: bool) -> tuple[list[int], list[list[dict]], int]:
    root, queue, inputs = _long_history_env(tmp_path)
    provider = _CapturingProvider(copy.deepcopy(queue))
    gateway = Gateway(load_models(), provider)
    registry = RoleRegistry(load_roles())
    toolset = TaskToolset(
        root, ["src", "tests"], whitelist=["node", "node --test"],
        timeout=10, env_allow=["PATH"], truncate=1200,
    )

    def noop_compaction(messages, **kwargs):
        return False

    original = None
    if not compact:
        from app.agents import runtime as runtime_module
        original = runtime_module.compact_tool_history
        runtime_module.compact_tool_history = noop_compaction
    try:
        await run_tool_agent(
            "coder", inputs, toolset, registry=registry, gateway=gateway,
            max_steps=40,
        )
    finally:
        if original is not None:
            from app.agents import runtime as runtime_module
            runtime_module.compact_tool_history = original
    return provider.request_chars, [copy.deepcopy(call["messages"]) for call in provider.calls], len(provider.queue)


def _assert_protocol_pairs(messages: list[dict]) -> None:
    pending: set[str] = set()
    for msg in messages:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            assert not pending, "previous tool calls missing responses before next assistant turn"
            pending = {str(call.get("id") or "") for call in msg["tool_calls"]}
            assert pending and all(pending)
        elif msg.get("role") == "tool":
            assert msg.get("tool_call_id") in pending
            pending.discard(str(msg["tool_call_id"]))
        else:
            assert not pending, "tool responses split from assistant tool_calls"
    assert not pending


def test_long_history_keeps_contract_and_bounded_tool_pairs(tmp_path, monkeypatch):
    old_chars, old_messages, old_left = asyncio.run(
        _run_trajectory(tmp_path / "old", monkeypatch, compact=False)
    )
    new_chars, new_messages, new_left = asyncio.run(
        _run_trajectory(tmp_path / "new", monkeypatch, compact=True)
    )
    assert len(old_chars) == len(new_chars) == 31
    assert old_left == new_left == 0
    assert max(new_chars) < max(old_chars), (max(new_chars), max(old_chars))
    assert sum(new_chars) < sum(old_chars), (sum(new_chars), sum(old_chars))
    # Every outbound request is protocol-valid in both trajectories.
    for messages in new_messages:
        _assert_protocol_pairs(messages)
    final = new_messages[-1]
    assert final[0]["role"] == "system" and final[1]["role"] == "user"
    assert "契约-约束-XYZ" in final[0]["content"] + final[1]["content"]
    flattened = "\n".join(str(m.get("content") or "") for m in final)
    assert SUMMARY_PREFIX in flattened
    assert "ASSERTION_UNIQUE_FAIL_42" in flattened
    assert any("src/a.txt" in str(m.get("content") or "") for m in final)
    # No extra model compression call: exactly one request per scripted step.
    assert len(new_chars) == 31
    assert max(new_chars) <= TOOL_HISTORY_MAX_CHARS + 12_000


def test_small_history_is_lossless():
    messages = [
        {"role": "system", "content": "rules 契约-完整"},
        {"role": "user", "content": "task body"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\":\"a\"}"}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "small output"},
    ]
    original = copy.deepcopy(messages)
    assert compact_tool_history(messages, max_chars=50_000, max_groups=20) is False
    assert messages == original
    assert total_message_chars(messages) == len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))


def test_read_file_is_segmented_and_reassembles_original(tmp_path):
    text = "".join(f"line-{i:03d}-内容-{i % 7}\n" for i in range(420))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "long.txt").write_text(text, encoding="utf-8")
    tools = TaskToolset(tmp_path, ["src"], whitelist=["node"], timeout=5, env_allow=["PATH"], truncate=1000)
    pieces: list[str] = []
    offset = 0
    seen_header = False
    for _ in range(20):
        output = asyncio.run(tools.execute("read_file", {"path": "src/long.txt", "offset": offset}))
        assert isinstance(output, str)
        if output.startswith("[read_file "):
            seen_header = True
            header, body = output.split("\n", 1)
            match = re.search(r"offset=(\d+) end=(\d+) total_chars=(\d+) remaining=(\d+) next_offset=(\w+)", header)
            assert match
            assert int(match.group(3)) == len(text)
            segment, _footer = body.rsplit("\n[segment end;", 1)
            pieces.append(segment)
            next_offset = match.group(5)
            if next_offset == "none":
                break
            offset = int(next_offset)
        else:
            pieces.append(output)
            break
    assert seen_header
    assert offset < len(text) or pieces
    assert "".join(pieces) == text
    # Bounded segment cap is enforced even when the model asks for more.
    bounded = asyncio.run(tools.execute("read_file", {"path": "src/long.txt", "offset": 0, "limit": 999999}))
    assert bounded.startswith("[read_file ")
    assert len(bounded) < len(text)


def test_write_then_read_returns_new_content_and_readonly_hides_write(tmp_path):
    (tmp_path / "src").mkdir()
    writable = TaskToolset(tmp_path, ["src"], whitelist=["node"], timeout=5, env_allow=["PATH"], truncate=4000)
    result = asyncio.run(writable.execute("write_file", {"path": "src/new.txt", "content": "新内容\n123"}))
    assert result.get("ok") is True
    assert asyncio.run(writable.execute("read_file", {"path": "src/new.txt"})) == "新内容\n123"
    spec = next(s for s in writable.specs if s["function"]["name"] == "read_file")
    assert "offset" in spec["function"]["parameters"]["properties"]
    write_spec = next(s for s in writable.specs if s["function"]["name"] == "write_file")
    assert "truncated" in write_spec["function"]["description"]
    # A read-only identity never exposes write tools and denies writes even if called directly.
    readonly = TaskToolset(
        tmp_path, ["src"], whitelist=["node"], timeout=5, env_allow=["PATH"],
        request_revision=lambda *_: None, read_only=True, truncate=4000,
    )
    names = {s["function"]["name"] for s in readonly.specs}
    assert "write_file" not in names
    assert {"read_file", "list_dir"}.issubset(names)
    denied = asyncio.run(readonly.execute("write_file", {"path": "src/escape.txt", "content": "no"}))
    assert denied.get("ok") is False and denied.get("error_category") == "read_only_role_denied"
    assert not (tmp_path / "src" / "escape.txt").exists()


def test_agent_hides_write_tools_for_readonly_role(tmp_path):
    provider = _CapturingProvider([{"done": True, "summary": "read only review", "files": []}])
    gateway = Gateway(load_models(), provider)
    registry = RoleRegistry(load_roles())
    registry.roles["coder"].tools = ["read_file"]
    toolset = TaskToolset(
        tmp_path, ["src"], whitelist=["node"], timeout=5, env_allow=["PATH"],
        request_revision=lambda *_: None, read_only=True, truncate=4000,
    )
    result = asyncio.run(run_tool_agent(
        "coder", {"task_card": {"code": "T-01"}}, toolset,
        registry=registry, gateway=gateway, max_steps=3,
    ))
    assert result["done"] is True
    tools = provider.calls[0]["tools"] or []
    names = {((s.get("function") or {}).get("name")) for s in tools}
    assert "write_file" not in names
    assert "request_task_revision" not in names
    assert "read_file" in names


def test_truncation_keeps_total_and_failure_diagnostics_first(tmp_path):
    text = "a" * 2000
    out = truncate_output(text, 100, hint="read the next segment")
    assert out.startswith("a" * 100)
    assert "[TRUNCATED: 1900 chars omitted" in out
    assert "total_chars=2000" in out and "read the next segment" in out
    assert truncate_output("short", 100) == "short"

    failing = "noise\n" * 400 + "AssertionError: expected income|expense got 收入\n" + "tail\n" * 400
    bounded = _truncate_command_failure(failing, 400, 1)
    assert "failure evidence (exit=1)" in bounded
    assert "AssertionError: expected income|expense got 收入" in bounded
    assert "exit_code=1" in bounded and "[TRUNCATED:" in bounded
    assert len(bounded) <= 1200

    # Real sandbox command output keeps failing diagnostics inside the bound.
    script = tmp_path / "emit.cjs"
    script.write_text(
        "console.log('noise '.repeat(1200));"
        "console.log('AssertionError: expected 2 got 3');"
        "process.exit(1);\n",
        encoding="utf-8",
    )
    result = asyncio.run(run_command(
        ["node", "emit.cjs"], cwd=tmp_path, whitelist=["node"], timeout=10,
        env_allow=["PATH"], truncate=300,
    ))
    assert result["exit_code"] == 1 and result["truncated"] is True
    assert "AssertionError: expected 2 got 3" in result["output"]
    assert "exit_code=1" in result["output"] and "[TRUNCATED:" in result["output"]
