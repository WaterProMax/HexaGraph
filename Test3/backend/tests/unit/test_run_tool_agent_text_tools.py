"""Test3 工具协议：正文里的工具意图必须被执行，不能当最终结果提前返回。

全部离线：ScriptedProvider + 临时目录上的 TaskToolset，不打真实模型。
覆盖课堂 run 09182750 里真实出现过的 6 种正文形态。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents.runtime import (
    NO_TOOL_CALL_SUMMARY,
    RoleRegistry,
    is_completion_payload,
    recover_markup_tool_calls,
    recover_text_tool_calls,
    run_tool_agent,
    tool_agent_failure_summary,
)
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.llm.types import LLMResult
from app.settings import load_models, load_roles
from app.tools.taskset import TaskToolset


def _toolset(tmp_path: Path) -> TaskToolset:
    return TaskToolset(
        tmp_path,
        ["a.txt"],
        whitelist=["pytest"],
        timeout=5,
        env_allow=["PATH"],
        truncate=8000,
    )


def _text_result(payload: dict) -> LLMResult:
    """模型把工具意图写进正文：parsed 有值、原生 tool_calls 为空。"""
    return LLMResult(text=json.dumps(payload, ensure_ascii=False), parsed=payload)


async def _run(tmp_path: Path, queue: list, *, max_steps: int = 6, toolset=None):
    provider = ScriptedProvider(queue)
    gw = Gateway(load_models(), provider)
    tools = toolset if toolset is not None else _toolset(tmp_path)
    result = await run_tool_agent(
        "coder",
        {"task_card": {"code": "T-01"}},
        tools,
        registry=RoleRegistry(load_roles()),
        gateway=gw,
        max_steps=max_steps,
    )
    return result, provider, tools


def _tool_messages(provider: ScriptedProvider, call_index: int) -> list[dict]:
    messages = provider.calls[call_index]["messages"]
    return [m for m in messages if m.get("role") == "tool"]


# --- 纯函数：还原规则 ---------------------------------------------------------


def test_recover_function_string_form() -> None:
    specs = _toolset(Path(".")).specs
    payload = {"done": False, "tool_calls": [{"function": "list_dir", "arguments": {"path": "."}}]}
    assert recover_text_tool_calls(payload, specs) == [
        {"id": "call_0", "name": "list_dir", "arguments": {"path": "."}}
    ]


def test_recover_tool_name_tool_input_form() -> None:
    specs = _toolset(Path(".")).specs
    payload = {"done": False, "tool_calls": [{"tool_name": "list_dir", "tool_input": {"path": "."}}]}
    assert recover_text_tool_calls(payload, specs) == [
        {"id": "call_0", "name": "list_dir", "arguments": {"path": "."}}
    ]


def test_recover_standard_name_arguments_form() -> None:
    specs = _toolset(Path(".")).specs
    payload = {"tool_calls": [{"name": "list_dir", "arguments": {"path": "."}}]}
    assert recover_text_tool_calls(payload, specs) == [
        {"id": "call_0", "name": "list_dir", "arguments": {"path": "."}}
    ]


def test_recover_action_form_and_argument_aliases() -> None:
    specs = _toolset(Path(".")).specs
    for key in ("action_input", "arguments", "input"):
        payload = {"thought": "看一下目录", "action": "list_dir", key: {"path": "."}}
        assert recover_text_tool_calls(payload, specs) == [
            {"id": "call_0", "name": "list_dir", "arguments": {"path": "."}}
        ], key
    # 只有 action 没有参数：参数用 {}
    assert recover_text_tool_calls({"thought": "x", "action": "list_dir"}, specs) == [
        {"id": "call_0", "name": "list_dir", "arguments": {}}
    ]


def test_recover_json_string_arguments() -> None:
    specs = _toolset(Path(".")).specs
    payload = {"tool_calls": [{"name": "list_dir", "arguments": '{"path": "."}'}]}
    assert recover_text_tool_calls(payload, specs) == [
        {"id": "call_0", "name": "list_dir", "arguments": {"path": "."}}
    ]


def test_recover_refuses_unparseable_forms() -> None:
    specs = _toolset(Path(".")).specs
    cases = [
        {"thought": "x", "plan": "y"},  # 只有 plan，没有工具名
        {"done": False, "thought": "x", "plan": "y"},
        {"output": "o", "steps": ["list_dir(.)"]},  # 自由文本，禁止正则猜参数
        {"tool_calls": []},
        {"done": False, "tool_calls": []},
        {"tool_calls": [{"name": "rm_rf", "arguments": {}}]},  # 未知工具名
        {"action": "rm_rf", "action_input": {}},
        {"tool_calls": [{"name": "list_dir", "arguments": "not json"}]},
        {"tool_calls": ["list_dir(.)"]},
        None,
        "list_dir",
        ["list_dir"],
    ]
    for payload in cases:
        assert recover_text_tool_calls(payload, specs) == [], payload


def test_completion_payload_is_not_recovered() -> None:
    specs = _toolset(Path(".")).specs
    assert is_completion_payload({"done": True, "summary": "ok", "files": []})
    assert is_completion_payload({"summary": "ok", "files": []})
    assert not is_completion_payload({"done": False, "thought": "x"})
    assert not is_completion_payload({"done": False, "tool_calls": []})
    assert not is_completion_payload(None)
    done_with_tools = {"done": True, "tool_calls": [{"name": "list_dir", "arguments": {}}]}
    assert is_completion_payload(done_with_tools)
    assert recover_text_tool_calls(done_with_tools, specs) == []


# --- 循环：文本工具意图必须真正执行 -------------------------------------------


@pytest.mark.asyncio
async def test_text_function_arguments_tool_is_executed(tmp_path: Path) -> None:
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    intent = {"done": False, "tool_calls": [{"function": "list_dir", "arguments": {"path": "."}}]}
    result, provider, _tools = await _run(
        tmp_path, [_text_result(intent), {"done": True, "summary": "ok"}]
    )
    assert result == {"done": True, "summary": "ok"}
    assert len(provider.calls) == 2
    second = provider.calls[1]["messages"]
    assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in second)
    tool_msgs = _tool_messages(provider, 1)
    assert tool_msgs and tool_msgs[0]["tool_call_id"] == "call_0"
    assert "marker.txt" in json.loads(tool_msgs[0]["content"])


@pytest.mark.asyncio
async def test_text_tool_name_tool_input_tool_is_executed(tmp_path: Path) -> None:
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    intent = {"done": False, "tool_calls": [{"tool_name": "list_dir", "tool_input": {"path": "."}}]}
    result, provider, _tools = await _run(
        tmp_path, [_text_result(intent), {"done": True, "summary": "ok"}]
    )
    assert result == {"done": True, "summary": "ok"}
    assert len(provider.calls) == 2
    second = provider.calls[1]["messages"]
    assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in second)
    assert "marker.txt" in json.loads(_tool_messages(provider, 1)[0]["content"])


@pytest.mark.asyncio
async def test_text_action_tool_is_executed(tmp_path: Path) -> None:
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    intent = {"thought": "先看目录", "action": "list_dir", "action_input": {"path": "."}}
    result, provider, _tools = await _run(
        tmp_path, [_text_result(intent), {"done": True, "summary": "ok"}]
    )
    assert result == {"done": True, "summary": "ok"}
    assert len(provider.calls) == 2
    assert "marker.txt" in json.loads(_tool_messages(provider, 1)[0]["content"])


@pytest.mark.asyncio
async def test_text_intent_without_parsed_uses_text_json(tmp_path: Path) -> None:
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    intent = {"tool_calls": [{"name": "list_dir", "arguments": {"path": "."}}]}
    first = LLMResult(text=json.dumps(intent, ensure_ascii=False), parsed=None)
    result, provider, _tools = await _run(tmp_path, [first, {"done": True, "summary": "ok"}])
    assert result == {"done": True, "summary": "ok"}
    assert "marker.txt" in json.loads(_tool_messages(provider, 1)[0]["content"])


@pytest.mark.asyncio
async def test_native_tool_calls_still_execute(tmp_path: Path) -> None:
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    queue = [
        {"tool_calls": [{"id": "c1", "name": "list_dir", "arguments": {"path": "."}}]},
        {"done": True, "summary": "ok"},
    ]
    result, provider, _tools = await _run(tmp_path, queue)
    assert result == {"done": True, "summary": "ok"}
    assert _tool_messages(provider, 1)[0]["tool_call_id"] == "c1"


@pytest.mark.asyncio
async def test_schema_wrapped_completion_in_prose_is_accepted(tmp_path: Path) -> None:
    text = (
        "任务已经完成。\n"
        '{"CoderDone": {"done": true, "summary": "骨架已写好", "files": ["src/convert.py"]}}'
    )
    result, provider, _tools = await _run(tmp_path, [LLMResult(text=text, parsed=None)])
    assert result["done"] is True
    assert result["summary"] == "骨架已写好"
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_fenced_completion_in_prose_is_accepted(tmp_path: Path) -> None:
    text = (
        "验证通过。\n\nCoderDone JSON:\n```json\n"
        '{"done": true, "summary": "wrote the stub", "files": ["src/convert.py"]}\n'
        "```\n"
    )
    result, provider, tools = await _run(tmp_path, [LLMResult(text=text, parsed=None)])
    assert result["done"] is True
    assert result["files"] == ["src/convert.py"]
    assert len(provider.calls) == 1
    assert tools.written == []


@pytest.mark.asyncio
async def test_completion_returns_immediately_without_tools(tmp_path: Path) -> None:
    payload = {"done": True, "summary": "ok", "files": []}
    result, provider, tools = await _run(tmp_path, [_text_result(payload)])
    assert result == payload
    assert len(provider.calls) == 1
    assert tools.written == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"done": False, "thought": "x", "plan": "y"},
        {"tool_calls": []},
        {"done": False, "tool_calls": [{"name": "rm_rf", "arguments": {}}]},
        {"output": "o", "steps": ["list_dir(.)"]},
    ],
    ids=["plan-only", "empty-tool-calls", "unknown-tool", "free-text-steps"],
)
async def test_unrecoverable_payload_fails_fast_without_execution(tmp_path: Path, payload: dict) -> None:
    tools = _toolset(tmp_path)
    executed: list[str] = []
    original = tools.execute

    async def spy(name, arguments):
        executed.append(name)
        return await original(name, arguments)

    tools.execute = spy
    result, provider, _tools = await _run(tmp_path, [_text_result(payload)], toolset=tools)
    assert result["done"] is False
    assert result["summary"] == "模型未以工具调用格式返回"
    assert result["summary"] == NO_TOOL_CALL_SUMMARY
    assert "raw_text" in result
    assert len(provider.calls) == 1  # 不空转 30 步
    assert executed == []


@pytest.mark.asyncio
async def test_max_tool_steps_only_after_loop_exhausted(tmp_path: Path) -> None:
    queue = [
        {"tool_calls": [{"id": "c1", "name": "list_dir", "arguments": {"path": "."}}]},
        {"tool_calls": [{"id": "c2", "name": "list_dir", "arguments": {"path": "."}}]},
    ]
    result, provider, _tools = await _run(tmp_path, queue, max_steps=2)
    assert result == {"done": False, "summary": "max tool steps"}
    assert len(provider.calls) == 2


# --- 外层失败文案：共享常量，不再滥用 max tool steps ---------------------------


def test_tool_agent_failure_summary() -> None:
    assert tool_agent_failure_summary({"done": False, "summary": "max tool steps"}) == "max tool steps"
    assert (
        tool_agent_failure_summary({"done": False, "summary": "模型未以工具调用格式返回"})
        == "模型未以工具调用格式返回"
    )
    assert tool_agent_failure_summary({"done": False}) == "模型未以工具调用格式返回"
    assert tool_agent_failure_summary({"done": False, "summary": ""}) == "模型未以工具调用格式返回"
    assert tool_agent_failure_summary({"done": False, "summary": "pytest 失败"}) == "pytest 失败"


def test_services_layer_uses_the_same_failure_helper() -> None:
    from app.services import runtime as services_runtime

    assert services_runtime.tool_agent_failure_summary is tool_agent_failure_summary


# --- 纯函数：Qwen/Hermes 风格 <function=...> 标签正文还原 ------------------------
#
# 课堂 run 09182750 T1 第二次尝试最后一轮的真实正文：工具已执行过，但模型把
# run_command 写成了标签文本而不是原生 tool_calls。夹具按原文结构覆盖空白与
# 标签（含末尾悬空的 </tool_call>），有/无 <tool_call> 包装都要还原成同一条调用。

T1_RUN_COMMAND_MARKUP = """<function=run_command>
<parameter=cmd>
["python", "-m", "pytest", "-q", "tests/test_app_base.py"]
</parameter>
</function>
</tool_call>
"""

T1_RUN_COMMAND_WRAPPED = "<tool_call>\n" + T1_RUN_COMMAND_MARKUP

T1_RUN_COMMAND_CALL = {
    "id": "call_0",
    "name": "run_command",
    "arguments": {"cmd": ["python", "-m", "pytest", "-q", "tests/test_app_base.py"]},
}


def test_recover_t1_function_markup_with_and_without_wrapper() -> None:
    specs = _toolset(Path(".")).specs
    assert recover_markup_tool_calls(T1_RUN_COMMAND_MARKUP, specs) == [T1_RUN_COMMAND_CALL]
    assert recover_markup_tool_calls(T1_RUN_COMMAND_WRAPPED, specs) == [T1_RUN_COMMAND_CALL]


def test_recover_function_eq_list_dir_path() -> None:
    specs = _toolset(Path(".")).specs
    text = "<function=list_dir><parameter=path>.</parameter></function>"
    assert recover_markup_tool_calls(text, specs) == [
        {"id": "call_0", "name": "list_dir", "arguments": {"path": "."}}
    ]


def test_recover_function_name_attribute_variant() -> None:
    specs = _toolset(Path(".")).specs
    text = '<function name="list_dir"><parameter=path>.</parameter></function>'
    assert recover_markup_tool_calls(text, specs) == [
        {"id": "call_0", "name": "list_dir", "arguments": {"path": "."}}
    ]


def test_recover_parameter_json_values() -> None:
    specs = _toolset(Path(".")).specs
    quoted = '<function=list_dir><parameter=path>"."</parameter></function>'
    assert recover_markup_tool_calls(quoted, specs) == [
        {"id": "call_0", "name": "list_dir", "arguments": {"path": "."}}
    ]
    obj = '<function=write_file><parameter=path>a.txt</parameter><parameter=content>{"ok": true}</parameter></function>'
    assert recover_markup_tool_calls(obj, specs) == [
        {
            "id": "call_0",
            "name": "write_file",
            "arguments": {"path": "a.txt", "content": {"ok": True}},
        }
    ]


def test_recover_multiple_function_blocks_in_order() -> None:
    specs = _toolset(Path(".")).specs
    text = (
        "<function=list_dir><parameter=path>.</parameter></function>"
        "<function=read_file><parameter=path>a.txt</parameter></function>"
    )
    assert recover_markup_tool_calls(text, specs) == [
        {"id": "call_0", "name": "list_dir", "arguments": {"path": "."}},
        {"id": "call_1", "name": "read_file", "arguments": {"path": "a.txt"}},
    ]


def test_recover_markup_unknown_tool_in_batch_returns_empty() -> None:
    specs = _toolset(Path(".")).specs
    text = (
        "<function=list_dir><parameter=path>.</parameter></function>"
        "<function=rm_rf><parameter=path>.</parameter></function>"
    )
    assert recover_markup_tool_calls(text, specs) == []


def test_recover_markup_refuses_incomplete_unknown_and_prose() -> None:
    specs = _toolset(Path(".")).specs
    cases = [
        "<function=list_dir><parameter=path>.</parameter>",  # 缺 </function>
        "<function=list_dir><parameter=path>.</function>",  # 参数标签残缺
        "<function=rm_rf><parameter=path>.</parameter></function>",
        "请运行 pytest tests/test_app_base.py",
        "list_dir(.)",
        None,
        "",
    ]
    for text in cases:
        assert recover_markup_tool_calls(text, specs) == [], text


@pytest.mark.asyncio
async def test_markup_list_dir_is_executed_in_tool_loop(tmp_path: Path) -> None:
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    first = LLMResult(
        text="<function=list_dir><parameter=path>.</parameter></function>",
        parsed=None,
        tool_calls=[],
    )
    result, provider, _tools = await _run(tmp_path, [first, {"done": True, "summary": "ok"}])
    assert result == {"done": True, "summary": "ok"}
    assert len(provider.calls) == 2
    second = provider.calls[1]["messages"]
    assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in second)
    tool_msgs = _tool_messages(provider, 1)
    assert tool_msgs and tool_msgs[0]["tool_call_id"] == "call_0"
    assert "marker.txt" in json.loads(tool_msgs[0]["content"])


@pytest.mark.asyncio
async def test_empty_response_nudges_and_recovers(tmp_path: Path) -> None:
    empty = LLMResult(text="", parsed=None, tool_calls=[])
    result, provider, _tools = await _run(tmp_path, [empty, {"done": True, "summary": "recovered"}])
    assert result == {"done": True, "summary": "recovered"}
    assert len(provider.calls) == 2
    assert any(m.get("role") == "user" and "空内容" in str(m.get("content", "")) for m in provider.calls[1]["messages"])


@pytest.mark.asyncio
async def test_repeated_empty_responses_fail_after_retry_limit(tmp_path: Path) -> None:
    empties = [LLMResult(text="", parsed=None, tool_calls=[]) for _ in range(4)]
    result, provider, _tools = await _run(tmp_path, empties, max_steps=6)
    assert result["done"] is False
    assert result["summary"] == NO_TOOL_CALL_SUMMARY
    assert len(provider.calls) == 3  # initial + 2 retries
