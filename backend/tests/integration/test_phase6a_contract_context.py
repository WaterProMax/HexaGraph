"""Phase 6A A1: approved contract context reaches worker and reviewer.

Offline only: scripted capture gateways at the model boundary, isolated temp
data dir, no real provider calls, no product repo/user ports.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agents.runtime import RoleRegistry, call_agent, run_tool_agent
from app.docs.checks import check_task_graph
from app.execution.task_contract import (
    check_graph_contract,
    contract_blockers,
    resolve_task_contract,
)
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.docs import DesignDoc, SpecDoc, TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles


def _spec() -> dict:
    return {
        "features": [
            {
                "code": "F1",
                "kind": "功能",
                "title": "记录收支",
                "story": "用户记录一笔收支",
                "scenario": "新增账目",
                "priority": "P0",
                "impact": "核心记账",
                "acceptance": [
                    "category 只能是 income 或 expense（UI 可显示 收入/支出，但外部契约值保持英文）",
                    "amount 必须是正的十进制字符串，最多两位小数",
                ],
                "sources": ["讨论"],
            },
            {
                "code": "F2",
                "kind": "功能",
                "title": "PRIVATE_F2_UNRELATED",
                "acceptance": ["PRIVATE_F2_ACCEPTANCE"],
                "sources": ["讨论"],
            },
        ],
        "nonfunc": [
            {
                "code": "N1",
                "kind": "非功能",
                "title": "持久化",
                "acceptance": ["刷新后数据仍在"],
                "sources": ["讨论"],
            }
        ],
    }


def _design(*, conflict: bool = False, provider: str = "M2") -> dict:
    record = {
        "name": "Record",
        "description": "共享账目记录",
        "fields": [
            {"name": "category", "type": "string", "required": True, "description": "income|expense"},
            {"name": "amount", "type": "string", "required": True, "description": "正十进制字符串，最多两位小数"},
        ],
        "constraints": [
            "category=income|expense",
            "amount=positive decimal string with at most 2 decimal places",
        ],
    }
    modules = [
        {
            "code": "M2",
            "name": "账目服务",
            "responsibility": "实现收支记录与查询",
            "sources": ["F1"],
            "provides": ["C4", "C5"],
            "depends_on": [],
            "data": ["Record"],
        },
        {
            "code": "M1",
            "name": "M1_PRIVATE_MODULE",
            "responsibility": "PRIVATE_M1_RESPONSIBILITY",
            "sources": ["F1"],
            "provides": ["C1"] if not conflict else ["C1", "C2"],
            "depends_on": [],
            "data": ["Record"],
        },
        {
            "code": "M3",
            "name": "M3_PRIVATE_MODULE",
            "responsibility": "PRIVATE_M3_RESPONSIBILITY",
            "sources": ["F1"],
            "provides": ["C1", "C2"] if conflict else [],
            "depends_on": [],
            "data": ["Record"],
        },
    ]
    interfaces = [
        {
            "code": "C4",
            "provider": "M2",
            "consumers": ["M2"],
            "inputs": [
                {"name": "category", "type": "string", "required": True, "description": "income|expense"},
                {"name": "amount", "type": "string", "required": True, "description": "positive decimal string max 2 decimals"},
            ],
            "outputs": [
                {"name": "id", "type": "string", "required": True, "description": "记录编号 C4_CALLABLE_CONTRACT"},
            ],
            "errors": ["invalid_category", "invalid_amount"],
        },
        {
            "code": "C5",
            "provider": "M2",
            "consumers": ["M2"],
            "inputs": [],
            "outputs": [
                {"name": "records", "type": "array", "required": True, "description": "账目列表"},
            ],
            "errors": [],
        },
        {
            "code": "C1",
            "provider": provider if conflict else "M1",
            "consumers": ["M2"],
            "inputs": [],
            "outputs": [
                {"name": "C1_OUTPUT_BODY", "type": "string", "required": True, "description": "C1_CALLABLE_CONTRACT"},
            ],
            "errors": [],
        },
        {
            "code": "C2",
            "provider": provider if conflict else "M3",
            "consumers": ["M2"],
            "inputs": [],
            "outputs": [
                {"name": "C2_OUTPUT_BODY", "type": "string", "required": True, "description": "C2_CALLABLE_CONTRACT"},
            ],
            "errors": [],
        },
    ]
    return {"modules": modules, "interfaces": interfaces, "data": [record], "decisions": []}


def _card(code: str = "T-02", *, module: str = "M2", inputs=None, sources=None, role: str = "coder") -> TaskCard:
    return TaskCard.model_validate(
        {
            "code": code,
            "title": f"任务 {code}",
            "kind": "impl" if role == "coder" else "test",
            "module": module,
            "sources": sources if sources is not None else ["F1"],
            "description": "实现并验证任务契约",
            "inputs": inputs or [],
            "write_set": ["src/app.py"],
            "outputs": ["src/app.py"],
            "acceptance": [{"cmd": ["python", "-m", "pytest", "-q"], "pass_criteria": "ok", "from_criterion": "F1"}],
            "depends_on": [],
            "points": 2,
            "priority": "P0",
            "role": role,
        }
    )


def _task(run, card: TaskCard, *, prev_output: str = "", review_issues=None, rework_context=None) -> dict:
    return {
        "id": f"{run.id}:{card.code}",
        "code": card.code,
        "state": "ready",
        "revision": 1,
        "card": card.model_dump(),
        "repair_rounds": 0,
        "signatures": [],
        "evidence": [],
        "paused": False,
        "locked_by": "",
        "tokens_used": 0,
        "prev_output": prev_output,
        "review_issues": list(review_issues or []),
        "rework_context": rework_context,
    }


class _CaptureGateway:
    def __init__(self, responses: list | None = None) -> None:
        self.requests: list[dict] = []
        self.responses = list(responses or [])
        self.stats = SimpleNamespace(calls=0, tokens_in=0, tokens_out=0)

    async def complete(self, slot, messages, **kwargs):
        self.requests.append({"slot": slot, "messages": copy.deepcopy(messages), "kwargs": copy.deepcopy(kwargs)})
        if self.responses:
            return self.responses.pop(0)
        return SimpleNamespace(tool_calls=[], parsed={"verdict": "pass", "issues": []}, text="", finish_reason="stop")


class _DummyToolset:
    specs = [{"name": "read_file", "description": "read", "parameters": {"type": "object"}}]
    written: list[str] = []

    async def execute(self, name, arguments):
        return "tool-ok"


@pytest.fixture
async def bench(tmp_path: Path):
    wb = Workbench(Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), tmp_path)
    project = wb.create_project("A1-project")
    run = wb.create_run(project["id"], "idea")
    yield SimpleNamespace(bench=wb, run=run)
    await wb.close()


async def _worker_and_reviewer_requests(bench, run, card: TaskCard, task: dict, *, role: str = "coder") -> tuple[list[dict], list[dict]]:
    visible = bench._task_visible_inputs(run, card.code, card, task)
    snapshot, meta = bench._build_task_context(run, card.code, card)
    assert {"C4", "C5"} <= set(meta["task_contract_summary"]["interface_codes"])
    worker_gateway = _CaptureGateway(
        [
            SimpleNamespace(
                tool_calls=[{"id": "call_1", "name": "read_file", "arguments": {"path": "src/app.py"}}],
                parsed=None,
                text="",
                finish_reason="tool_calls",
            ),
            SimpleNamespace(tool_calls=[], parsed={"done": True, "summary": "done", "files": ["src/app.py"]}, text="", finish_reason="stop"),
        ]
    )
    result = await run_tool_agent(
        role,
        visible,
        _DummyToolset(),
        registry=bench.registry,
        gateway=worker_gateway,
        max_steps=4,
        context_block=snapshot.render(),
    )
    assert result["done"] is True
    review_inputs = bench._review_visible_inputs(
        run,
        card.code,
        card,
        task,
        "diff --git a/src/app.py b/src/app.py\n+category = '收入'",
        "9 passed",
        judged={"passed": True, "exit_code": 0, "zero_tests": False, "all_skipped": False},
        command_results=[{"cmd": ["python", "-m", "pytest", "-q"], "exit_code": 0, "output": "9 passed"}],
    )
    reviewer_gateway = _CaptureGateway(
        [
            SimpleNamespace(
                tool_calls=[],
                parsed={"verdict": "pass", "issues": []},
                text='{"verdict":"pass","issues":[]}',
                finish_reason="stop",
            )
        ]
    )
    await call_agent(
        "code_reviewer",
        review_inputs,
        registry=bench.registry,
        gateway=reviewer_gateway,
    )
    return worker_gateway.requests, reviewer_gateway.requests


@pytest.mark.asyncio
async def test_worker_and_reviewer_receive_same_approved_contract(bench) -> None:
    run = bench.run
    c4 = _card("T-02", module="M2", inputs=["C4"], sources=["F1"])
    task = _task(run, c4)
    run.tasks[c4.code] = task
    run.artifacts["spec"] = _spec()
    run.artifacts["design"] = _design()
    run.artifacts["plan"] = {"tasks": [c4.model_dump()]}

    worker_requests, reviewer_requests = await _worker_and_reviewer_requests(bench.bench, run, c4, task)

    # First coder turn, after-tool next turn, and reviewer all receive the
    # original interface body / shared Record / source versions.
    assert len(worker_requests) == 2
    first_user = worker_requests[0]["messages"][1]["content"]
    next_turn_blob = json.dumps(worker_requests[1]["messages"], ensure_ascii=False)
    review_blob = reviewer_requests[0]["messages"][1]["content"]
    for blob in (first_user, next_turn_blob):
        assert "task_contract" in blob
        assert "C4_CALLABLE_CONTRACT" in blob or "positive decimal string" in blob
        assert "PRIVATE_F2_UNRELATED" not in blob
        assert "PRIVATE_M3_RESPONSIBILITY" not in blob
    assert "C4_CALLABLE_CONTRACT" in first_user
    assert "income|expense" in first_user
    assert "Record" in first_user
    assert "amount" in first_user
    assert "sources" not in first_user or "F1" in first_user
    assert "digest" in first_user
    assert '"version": "approved"' in first_user or "'version': 'approved'" in first_user
    assert "C4_CALLABLE_CONTRACT" in review_blob
    assert "income|expense" in review_blob
    assert "Record" in review_blob
    assert "test_results" in review_blob
    assert "9 passed" in review_blob
    assert "diff --git" in review_blob
    assert "PRIVATE_F2_UNRELATED" not in review_blob
    # Same contract summary/digests on both sides.
    worker_contract = bench.bench._task_visible_inputs(run, c4.code, c4, task)["task_contract"]
    review_contract = bench.bench._review_visible_inputs(
        run, c4.code, c4, task, "diff", "9 passed"
    )["task_contract"]
    assert worker_contract["summary"] == review_contract["summary"]
    assert worker_contract["spec"]["digest"] == review_contract["spec"]["digest"]
    assert worker_contract["design"]["digest"] == review_contract["design"]["digest"]
    assert "C4" in worker_contract["summary"]["interface_codes"]
    assert worker_contract["summary"]["data_names"] == ["Record"]

    # After-tool turn keeps complete protocol pairing, not just text.
    second_messages = worker_requests[1]["messages"]
    assert any(item.get("role") == "assistant" and item.get("tool_calls") for item in second_messages)
    assert any(item.get("role") == "tool" and item.get("tool_call_id") == "call_1" for item in second_messages)

    # Rework and the tester role use the same contract source with the failure.
    rework_task = _task(
        run,
        c4,
        prev_output="PREVIOUS_CONTRACT_FAILURE",
        review_issues=[{"text": "category must be income|expense", "blocking": True, "kind": "缺陷"}],
        rework_context={"problem_id": "P-1", "title": "契约不符", "detail": "amount 被写成数字"},
    )
    run.tasks[c4.code] = rework_task
    tester_card = _card("T-03", module="M2", inputs=["C4"], sources=["F1"], role="tester")
    tester_task = _task(run, tester_card, prev_output="PREVIOUS_CONTRACT_FAILURE")
    run.tasks[tester_card.code] = tester_task
    rework_visible = bench.bench._task_visible_inputs(run, c4.code, c4, rework_task)
    tester_visible = bench.bench._task_visible_inputs(run, tester_card.code, tester_card, tester_task)
    assert rework_visible["task_contract"]["facts"] == tester_visible["task_contract"]["facts"]
    assert rework_visible["task_contract"]["spec"] == tester_visible["task_contract"]["spec"]
    assert rework_visible["task_contract"]["design"] == tester_visible["task_contract"]["design"]
    assert "PREVIOUS_CONTRACT_FAILURE" in rework_visible["prev_output"]
    assert "C4_CALLABLE_CONTRACT" in json.dumps(rework_visible["task_contract"], ensure_ascii=False)
    assert "C4_CALLABLE_CONTRACT" in json.dumps(tester_visible["task_contract"], ensure_ascii=False)
    # Role templates see task_contract and never accidentally whitelist all fields.
    roles = bench.bench.registry
    for role_name in ("coder", "tester", "code_reviewer"):
        assert "task_contract" in roles.get(role_name).visible
    from app.agents.runtime import render_prompt

    rendered = render_prompt(roles.get("code_reviewer"), {"task_contract": {"marker": "CONTRACT_MARKER"}, "diff": "DIFF_MARKER"})
    assert "CONTRACT_MARKER" in rendered[1]["content"]
    assert "marker" not in roles.get("code_reviewer").visible


def test_contract_association_source_provider_consumer_and_private_content(bench) -> None:
    run = bench.run
    run.artifacts["spec"] = _spec()
    run.artifacts["design"] = _design()

    source_only = _card("T-10", module="M2", sources=["F1", "C1"])
    source_contract = resolve_task_contract(run, source_only, _task(run, source_only))
    assert {item["code"] for item in source_contract["facts"]["interfaces"]} >= {"C1"}
    assert "F1" in source_contract["summary"]["feature_codes"]

    provider_only = _card("T-11", module="M1", sources=["F1"])
    provider_contract = resolve_task_contract(run, provider_only, _task(run, provider_only))
    assert {item["code"] for item in provider_contract["facts"]["interfaces"]} >= {"C1"}
    assert any(item["code"] == "M1" for item in provider_contract["facts"]["modules"])

    consumer_only = _card("T-12", module="M2", sources=["F1"])
    consumer_contract = resolve_task_contract(run, consumer_only, _task(run, consumer_only))
    assert {item["code"] for item in consumer_contract["facts"]["interfaces"]} >= {"C1"}
    assert {item["name"] for item in consumer_contract["facts"]["data"]} == {"Record"}

    private_blob = json.dumps(consumer_contract, ensure_ascii=False)
    assert "PRIVATE_F2_UNRELATED" not in private_blob
    assert "PRIVATE_M3_RESPONSIBILITY" not in private_blob
    assert "PRIVATE_M1_RESPONSIBILITY" not in private_blob

    # Task-local interfaces cannot hide/replace approved facts.
    local_task = _task(run, consumer_only)
    local_task["interfaces"] = [{"code": "FAKE_LOCAL", "provider": "M9", "outputs": []}]
    local_contract = resolve_task_contract(run, consumer_only, local_task)
    assert "FAKE_LOCAL" not in json.dumps(local_contract, ensure_ascii=False)
    assert "C1" in {i["code"] for i in local_contract["facts"]["interfaces"]}

    # Source order is preserved and duplicates removed.
    dup_card = _card("T-13", module="M2", inputs=["C4", "C4"], sources=["F1", "F1"])
    dup_contract = resolve_task_contract(run, dup_card, _task(run, dup_card))
    assert dup_contract["summary"]["interface_codes"][0] == "C4"
    assert len(dup_contract["summary"]["interface_codes"]) == len(set(dup_contract["summary"]["interface_codes"]))


def test_shared_record_and_conflicting_provider_are_not_silently_overridden(bench) -> None:
    run = bench.run
    run.artifacts["spec"] = _spec()
    run.artifacts["design"] = _design(conflict=True, provider="M3")
    card = _card("T-20", module="M1", sources=["F1"])
    task = _task(run, card)
    run.tasks[card.code] = task
    contract = resolve_task_contract(run, card, task)
    # Shared data Record is visible through module data even without C2 in sources.
    record = next(item for item in contract["facts"]["data"] if item["name"] == "Record")
    assert "category=income|expense" in json.dumps(record, ensure_ascii=False)
    assert "amount=positive decimal string with at most 2 decimal places" in json.dumps(record, ensure_ascii=False)
    # UI labels are internal presentation; approved external contract stays english/string.
    blob = json.dumps(contract, ensure_ascii=False)
    assert "income|expense" in blob
    assert "PRIVATE_M3_RESPONSIBILITY" not in blob

    conflict = next(item for item in contract["conflicts"] if item["id"] == "C1")
    sources = {(item["source"], item["value"]) for item in conflict["sources"]}
    assert ("module:M1.provides", "C1") in sources
    assert ("module:M3.provides", "C1") in sources
    assert ("interface:C1.provider", "M3") in sources
    assert conflict["impact_tasks"] == ["T-20"]
    assert conflict["revision_entry"]
    assert contract_blockers(contract)
    assert check_graph_contract({"tasks": [card.model_dump()]}, _spec(), _design(conflict=True, provider="M3"))
    graph = TaskGraph(tasks=[card])
    spec_model = SpecDoc.model_validate(_spec())
    conflict_model = DesignDoc.model_validate(_design(conflict=True, provider="M3"))
    errors = check_task_graph(graph, spec_model, conflict_model, 40)
    assert any("C1" in error and "module:M1.provides" in error and "interface:C1.provider" in error for error in errors)

    # Explicit resolved variant (single approved provider) lets the task continue.
    resolved_design = _design(conflict=False, provider="M1")
    run.artifacts["design"] = resolved_design
    resolved = resolve_task_contract(run, card, task)
    assert resolved["conflicts"] == []
    assert not check_graph_contract({"tasks": [card.model_dump()]}, _spec(), resolved_design)
    resolved_model = DesignDoc.model_validate(resolved_design)
    errors = check_task_graph(graph, spec_model, resolved_model, 40)
    assert not any("契约提供方冲突" in error for error in errors)


def test_missing_contract_reference_reports_sources_impact_and_revision_entry(bench) -> None:
    run = bench.run
    run.artifacts["spec"] = _spec()
    run.artifacts["design"] = _design()
    card = _card("T-30", module="M2", inputs=["C999"], sources=["F1"])
    contract = resolve_task_contract(run, card, _task(run, card))
    missing = next(item for item in contract["missing"] if item["id"] == "C999")
    assert missing["impact_tasks"] == ["T-30"]
    assert missing["source"] == "task_card"
    assert contract_blockers(contract)
    errors = check_task_graph(
        TaskGraph(tasks=[card]),
        SpecDoc.model_validate(_spec()),
        DesignDoc.model_validate(_design()),
        40,
    )
    assert any("T-30" in error and "C999" in error for error in errors)
