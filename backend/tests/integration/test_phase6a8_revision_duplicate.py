"""Round 7: recoverable duplicate local-revision denial for equivalent pytest commands."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import DesignDoc, SpecDoc, TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles

TEST_FILE = "tests/test_api.py"
GOOD_TEST = "def test_ok():\n    assert True\n"


def _setup_case(tmp_path: Path, *, acceptance: list[str], description: str = "实现 HTTP API。"):
    provider = ScriptedProvider([])
    bench = Workbench(
        Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path,
        execution_policy=ExecutionPolicy(local_execution_authorized=True), project_auto_push=False,
    )
    project = bench.create_project("revision duplicate")
    run = bench.create_run(project["id"], "HTTP API")
    card = TaskCard(
        code="T-API", title="HTTP API", kind="impl", module="M1", sources=["F1"],
        description=description,
        write_set=["app/server.py", TEST_FILE], outputs=["app/server.py", TEST_FILE],
        depends_on=[], points=1, priority="P0", role="coder",
        acceptance=[AcceptanceCheck(cmd=acceptance, pass_criteria="tests pass", from_criterion="F1")],
    )
    design = DesignDoc(modules=[{"code": "M1", "name": "API", "responsibility": "HTTP", "sources": ["F1"]}])
    spec = SpecDoc(features=[{"code": "F1", "kind": "功能", "title": "API", "priority": "P0",
                              "acceptance": ["works"], "sources": []}])
    run.artifacts.update(plan=TaskGraph(tasks=[card]).model_dump(), design=design.model_dump(), spec=spec.model_dump())
    for key in ("SPEC", "DESIGN", "PLAN"):
        bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
    bench._materialize_tasks(run)
    return bench, run, provider, card


def _revision_call(test_file: str = TEST_FILE, description: str = "修改测试文件，改用标准库发起请求。"):
    return {
        "tool_calls": [{
            "name": "request_task_revision",
            "arguments": {
                "reason": "测试文件依赖 requests 库，但根据任务要求，不允许引入第三方依赖。",
                "description": description,
                "test_file": test_file,
            },
        }]
    }


def _tool_messages(call: dict) -> list[dict]:
    results = []
    for message in call["messages"]:
        if message.get("role") == "tool":
            content = message.get("content") or "{}"
            results.append(json.loads(content) if isinstance(content, str) else content)
    return results


@pytest.mark.parametrize(
    "acceptance",
    [
        ["python", "-m", "pytest", "-q", TEST_FILE],
        ["python", "-m", "pytest", TEST_FILE],
    ],
    ids=["q-difference", "exact"],
)
async def test_equivalent_existing_pytest_acceptance_is_recoverable_denial_and_attempt_continues(tmp_path, acceptance):
    bench, run, provider, _ = _setup_case(tmp_path, acceptance=acceptance)
    try:
        provider.queue[:] = [
            _revision_call(),
            {"tool_calls": [
                {"name": "write_file", "arguments": {"path": TEST_FILE, "content": GOOD_TEST}},
                {"name": "write_file", "arguments": {"path": "app/server.py", "content": "# probe\n"}},
            ]},
            {"done": True, "summary": "fixed existing file", "files": [TEST_FILE, "app/server.py"]},
            {"verdict": "pass", "issues": []},
        ]
        result = await bench.execute_task(run, "T-API")
        task = run.tasks["T-API"]
        assert task["state"] == "done", (result, task.get("last_error"))
        assert len(provider.calls) >= 3, "the same attempt must continue to write_file after the denial"
        denials = [item for item in _tool_messages(provider.calls[1]) if item.get("denied") is True]
        assert len(denials) == 1
        denial = denials[0]
        assert denial["ok"] is False
        assert "已授权" in denial["error"] and "验收" in denial["error"]
        assert "write_file" in denial["recovery"]
        assert task.get("revision_request") is None
        assert not task.get("revision_request_history")
        assert not any(g.get("kind") == "重排提案" for g in run.gates)
        assert len(task.get("attempt_history") or []) == 1
        assert any((e.get("kind") == "command" and "passed" in str(e.get("summary"))) for e in task.get("evidence") or [])
    finally:
        await bench.close()


@pytest.mark.parametrize(
    "acceptance",
    [
        ["python", "-m", "pytest", "-q", "-k", "special", TEST_FILE],
        ["python", "-m", "pytest", "-q", TEST_FILE + "::test_special"],
        ["python", "-m", "pytest", "-x", TEST_FILE],
        ["python", "-m", "pytest", "--maxfail=1", TEST_FILE],
        ["pytest", "-q", TEST_FILE],
    ],
    ids=["k-selection", "node-selector", "fail-fast", "maxfail", "different-executable"],
)
async def test_non_equivalent_flags_selectors_or_executor_still_allow_revision(tmp_path, acceptance):
    bench, run, provider, _ = _setup_case(tmp_path, acceptance=acceptance)
    try:
        provider.queue[:] = [_revision_call()]
        await bench.execute_task(run, "T-API")
        task = run.tasks["T-API"]
        assert task["state"] == "needs_human"
        assert task.get("revision_request") and task["revision_request"]["reason"]
        assert any(g.get("kind") == "重排提案" and g.get("status") == "pending" for g in run.gates)
        assert provider.calls, "request must run through real coder loop"
    finally:
        await bench.close()


async def test_missing_real_acceptance_in_write_set_still_allows_revision(tmp_path):
    bench, run, provider, _ = _setup_case(
        tmp_path, acceptance=["python", "-m", "pytest", "-q", "tests/test_other.py"],
    )
    try:
        provider.queue[:] = [_revision_call()]
        await bench.execute_task(run, "T-API")
        task = run.tasks["T-API"]
        assert task["state"] == "needs_human"
        assert task.get("revision_request")
        assert any(TEST_FILE in c["cmd"] for c in task["revision_request"]["patch"]["acceptance"])
    finally:
        await bench.close()


async def test_different_new_test_file_still_allows_revision(tmp_path):
    bench, run, provider, _ = _setup_case(
        tmp_path, acceptance=["python", "-m", "pytest", "-q", TEST_FILE],
    )
    try:
        provider.queue[:] = [_revision_call(test_file="tests/test_api_extra.py")]
        await bench.execute_task(run, "T-API")
        task = run.tasks["T-API"]
        assert task["state"] == "needs_human"
        assert task.get("revision_request")
        assert "tests/test_api_extra.py" in task["revision_request"]["patch"]["write_set"]
    finally:
        await bench.close()


async def test_three_consecutive_duplicate_revision_requests_stop_safely(tmp_path):
    bench, run, provider, _ = _setup_case(
        tmp_path, acceptance=["python", "-m", "pytest", "-q", TEST_FILE],
    )
    try:
        run.limits.setdefault("workflow_rework", {})["auto_same_baseline_repair"] = False
        provider.queue[:] = [_revision_call(), _revision_call(), _revision_call()]
        await bench.execute_task(run, "T-API")
        task = run.tasks["T-API"]
        assert len(provider.calls) == 3
        assert task["state"] in {"needs_human", "repair_exceeded", "budget_or_stuck"}
        assert "修订申请连续未通过" in str(task.get("last_error") or "")
        assert not task.get("revision_request")
        assert not any(g.get("kind") == "重排提案" for g in run.gates)
        assert len(task.get("attempt_history") or []) == 1
    finally:
        await bench.close()


async def test_write_outside_write_set_still_denied_after_recoverable_revision_denial(tmp_path):
    bench, run, provider, _ = _setup_case(
        tmp_path, acceptance=["python", "-m", "pytest", "-q", TEST_FILE],
    )
    try:
        provider.queue[:] = [
            _revision_call(),
            {"tool_calls": [
                {"name": "write_file", "arguments": {"path": "tests/not_allowed.py", "content": "x\n"}},
                {"name": "write_file", "arguments": {"path": TEST_FILE, "content": GOOD_TEST}},
                {"name": "write_file", "arguments": {"path": "app/server.py", "content": "# probe\n"}},
            ]},
            {"done": True, "summary": "wrote allowed files", "files": [TEST_FILE, "app/server.py"]},
            {"verdict": "pass", "issues": []},
        ]
        await bench.execute_task(run, "T-API")
        task = run.tasks["T-API"]
        assert task["state"] == "done", task.get("last_error")
        tools = _tool_messages(provider.calls[1])
        assert any(item.get("denied") is True and "write_scope_denied" == item.get("error_category") for item in tools)
        assert not (bench.run_directory(run) / "wt/T-API/tests/not_allowed.py").exists()
        assert (bench.run_directory(run) / "wt/T-API" / TEST_FILE).read_text() == GOOD_TEST
    finally:
        await bench.close()


async def test_input_file_upstream_revision_path_is_not_blocked(tmp_path):
    from app.schemas.docs import TaskCard, TaskGraph

    bench, run, provider, card = _setup_case(
        tmp_path, acceptance=["python", "-m", "pytest", "-q", TEST_FILE],
    )
    try:
        # Add a completed direct provider with the requested input file.
        upstream = TaskCard(
            code="T-UP", title="Store", kind="impl", module="M1", sources=["F1"],
            description="实现存储。", write_set=["src/store.py"], outputs=["src/store.py"],
            depends_on=[], points=1, priority="P0", role="coder",
            acceptance=[AcceptanceCheck(cmd=["python", "-m", "pytest", "-q", TEST_FILE], pass_criteria="ok", from_criterion="F1")],
        )
        card.inputs = ["src/store.py"]
        card.depends_on = ["T-UP"]
        run.artifacts["plan"] = TaskGraph(tasks=[upstream, card]).model_dump()
        bench._record_approved_baseline(run, "PLAN", run.artifacts["plan"])
        bench._materialize_tasks(run)
        run.tasks["T-UP"].update(state="done", tokens_used=10)
        run.tasks["T-API"]["card"] = card.model_dump()
        run.tasks["T-API"]["inputs"] = ["src/store.py"]
        provider.queue[:] = [{
            "tool_calls": [{
                "name": "request_task_revision",
                "arguments": {
                    "reason": "需要修正直接上游输入文件。",
                    "description": "同时修正上游输入文件并保留当前验收。",
                    "test_file": TEST_FILE,
                    "input_file": "src/store.py",
                },
            }],
        }]
        await bench.execute_task(run, "T-API")
        task = run.tasks["T-API"]
        assert task["state"] == "needs_human"
        assert task.get("revision_request")
        assert task["revision_request"]["patch"]["input_file"] == "src/store.py"
        assert task["revision_request"]["patch"]["acceptance"] == [
            {"cmd": ["python", "-m", "pytest", "-q", TEST_FILE], "pass_criteria": "tests pass", "from_criterion": "F1"}
        ]
        assert any(g.get("kind") == "重排提案" and g.get("status") == "pending" for g in run.gates)
    finally:
        await bench.close()


def test_equivalent_test_command_helper_preserves_non_python_exact_match():
    from app.workflow.rework.task_revision import test_command, test_command_equivalent

    assert test_command_equivalent(["node", "--test", "tests/model.test.js"], "tests/model.test.js")
    assert not test_command_equivalent(["node", "--test", "tests/other.test.js"], "tests/model.test.js")
    assert not test_command_equivalent(["node", "--test", "tests/model.test.js", "--test-name-pattern", "x"], "tests/model.test.js")
    assert test_command("tests/model.test.js") == ["node", "--test", "tests/model.test.js"]
