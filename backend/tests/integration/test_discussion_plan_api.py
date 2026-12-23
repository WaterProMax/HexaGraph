"""讨论流第 5 步（设计规格）与第 6 步（任务拆解）的 API 行为和 workflow 投影。"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.discussion import planning
from app.discussion.models import DecisionPackage, DiscussionBudget, DiscussionSession
from app.discussion.requirement_scope import initial_scope, normalize_scope
from app.discussion.session_store import DiscussionSessionStore
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.llm.types import LLMResult
from app.main import create_app
from app.services.runtime import RunState, Workbench
from app.settings import load_models, load_roles
from app.workflow.projection import project_workflow_projection

SPEC = {
    "chapters": ["用户与场景", "功能", "非功能需求", "还没定的问题", "附录"],
    "users": [{"name": "学生"}],
    "scenarios": [{"code": "S1", "title": "期末周找空位"}],
    "features": [
        {
            "code": "F1",
            "kind": "功能",
            "title": "查看空闲座位",
            "story": "学生查看座位",
            "scenario": "S1",
            "priority": "P0",
            "impact": "减少找座位时间",
            "acceptance": ["显示剩余座位数与开放时段"],
            "manual": [False],
            "sources": ["已批准的需求规格"],
            "out_of_scope": False,
        }
    ],
    "out_of_scope": [],
    "nonfunc": [],
    "open_questions": [],
    "review_followup": [],
}

DESIGN = {
    "chapters": ["概述", "模块", "接口", "数据", "决策", "预案", "附录"],
    "modules": [
        {"code": "M1", "name": "座位查询", "responsibility": "返回空闲座位", "sources": ["F1"], "provides": ["C1"], "depends_on": [], "data": []},
        {"code": "M2", "name": "学生端页面", "responsibility": "展示座位", "sources": ["F1"], "provides": [], "depends_on": ["M1"], "data": []},
    ],
    "interfaces": [
        {"code": "C1", "provider": "M1", "consumers": ["M2"], "inputs": [], "outputs": [], "errors": []}
    ],
    "data": [],
    "decisions": [],
    "contingencies": [],
    "appendix": "",
}

PACKAGES = [
    {"code": "W1", "title": "查询基座", "module": "M1", "summary": "座位查询", "sources": ["F1"]},
    {"code": "W2", "title": "查询测试", "module": "M1", "summary": "验收测试", "sources": ["F1"]},
    {"code": "W3", "title": "学生端页面", "module": "M2", "summary": "展示座位", "sources": ["F1"]},
]


def _task(code: str, kind: str, parent: str, module: str, deps: list[str], path: str) -> dict:
    return {
        "code": code, "title": code, "parent": parent, "kind": kind, "module": module,
        "sources": ["F1"], "description": code, "inputs": [],
        "write_set": [path], "outputs": [path],
        "acceptance": [{"cmd": ["python", "-m", "pytest", "-q"], "pass_criteria": "ok", "from_criterion": "F1"}],
        "depends_on": deps, "points": 1, "priority": "P0", "role": "coder",
    }


TASKS = [
    _task("T-01", "impl", "W1", "M1", [], "src/seats.py"),
    _task("T-02", "test", "W2", "M1", ["T-01"], "tests/test_seats.py"),
    _task("T-03", "impl", "W3", "M2", ["T-01"], "src/page.py"),
]

REVIEW_ARCH = {"reviewer": "架构", "dimension": "架构一致性", "score": 5, "opinions": [{"text": "ok", "kind": "验证类", "blocking": False}]}
REVIEW_QUALITY = {"reviewer": "质量", "dimension": "实现质量", "score": 5, "opinions": [{"text": "ok", "kind": "验证类", "blocking": False}]}


def _design_queue() -> list[dict]:
    """leader_spec → architect → 双评审。"""
    return [
        {"spec": copy.deepcopy(SPEC)},
        copy.deepcopy(DESIGN),
        copy.deepcopy(REVIEW_ARCH),
        copy.deepcopy(REVIEW_QUALITY),
    ]


def _plan_queue() -> list[dict]:
    """PackageOutline → scripted TaskBatch."""
    return [
        {"spec": copy.deepcopy(SPEC), "design": copy.deepcopy(DESIGN), "work_packages": copy.deepcopy(PACKAGES)},
        {"tasks": copy.deepcopy(TASKS)},
    ]


def _bot_body(name: str) -> dict:
    return {
        "display_name": name,
        "role_template": "developer",
        "provider_ref": "dashscope",
        "model": "qwen-plus",
        "slot": "coder",
        "secret_ref": "DASHSCOPE_API_KEY",
    }


def _client(app) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    )


@pytest.fixture
def app(tmp_path):
    app = create_app()
    app.state.workbench = Workbench(
        Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), tmp_path
    )
    return app


async def _project_with_leader(app) -> tuple[AsyncClient, str, str]:
    bench = app.state.workbench
    project_id = bench.create_project("P1")["id"]
    client = _client(app)
    leader = (await client.post("/api/bots", json=_bot_body("Leader"))).json()["bot_id"]
    await client.post(
        f"/api/projects/{project_id}/memberships",
        json={"bot_id": leader, "role_in_project": "dev", "is_leader": True},
    )
    return client, project_id, leader


async def _seed_session(bench, project_id: str, leader: str, *, approved: bool) -> str:
    session = DiscussionSession(
        session_id="S-1",
        project_id=project_id,
        leader_bot_id=leader,
        participant_bot_ids=[leader],
        status="approved" if approved else "converged_pending_human",
        current_round=1,
        budget=DiscussionBudget(),
        requirement_snapshot_hash="h" * 64,
        requirement_text="做一个自习座位系统",
        decision_package=(
            DecisionPackage(
                decision_id="D-1",
                session_id="S-1",
                requirement_snapshot_hash="h" * 64,
                proposal_ids=["p1"],
                dissent_items=[],
                hard_gate_summary={"coverage": True},
                body_md="# 需求",
                sha256="d" * 64,
            )
            if approved
            else None
        ),
    )
    async with bench.db_session() as db:
        await DiscussionSessionStore(db).create(session)
        await db.commit()
    return session.session_id


@pytest.mark.asyncio
async def test_plan_rejected_without_approved_spec_and_creates_no_run(app) -> None:
    bench = app.state.workbench
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=False)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/plan", headers={"X-Bot-Id": leader}
    )

    assert res.status_code == 409, res.text
    assert res.json()["error_category"] == "invalid_status"
    assert "需先确认需求规格" in res.json()["detail"]
    assert bench.runs == {}


@pytest.mark.asyncio
async def test_design_rejected_without_approved_spec(app) -> None:
    bench = app.state.workbench
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=False)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )

    assert res.status_code == 409, res.text
    assert bench.runs == {}


@pytest.mark.asyncio
async def test_plan_requires_design_approval_first(app) -> None:
    bench = app.state.workbench
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/plan", headers={"X-Bot-Id": leader}
    )

    assert res.status_code == 409, res.text
    assert res.json()["error_category"] == "design_not_approved"
    assert bench.runs == {}


@pytest.mark.asyncio
async def test_design_creates_stage5_run_with_design_gate(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(_design_queue())
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert res.status_code == 202, res.text
    run_id = res.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]
    assert run.engine.current == "5"
    assert run.artifacts["discussion_session_id"] == session_id
    assert run.artifacts["baseline_SPEC"] == "1.0"
    assert run.artifacts["design"]["modules"]
    assert run.artifacts["design_reviews"]
    assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
    assert [item["role"] for item in run.artifacts["design_progress"]["reviews"]] == [
        "review_arch", "review_quality"
    ]
    gate = run.gates[-1]
    assert gate["kind"] == "DESIGN基线确认"
    assert gate["status"] == "pending"
    assert not any(g["kind"] == "PLAN基线确认" for g in run.gates)

    run_view = await client.get(f"/api/runs/{run_id}")
    assert run_view.json()["workflow"]["stage"] == "design_pending"
    assert run_view.json()["workflow"]["design_approved"] is False
    assert run_view.json()["workflow"]["design_progress"]["status"] == "awaiting_confirmation"
    assert "artifacts" not in run_view.json()

    # 幂等：再次 /design 不重新生成。
    calls_before = len(provider.calls)
    again = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert again.status_code == 200, again.text
    assert again.json()["run_id"] == run_id
    assert len(provider.calls) == calls_before

    # 设计未确认前 /plan 仍被拒绝。
    premature = await client.post(
        f"/api/discussion-sessions/{session_id}/plan", headers={"X-Bot-Id": leader}
    )
    assert premature.status_code == 409
    assert premature.json()["error_category"] == "design_not_approved"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "feedback"),
    [
        (LLMResult(text='{"spec": {', finish_reason="length"), "输出上限"),
        (LLMResult(text='{"spec": {', finish_reason="stop"), "第 1 行第"),
        (LLMResult(text="[]", finish_reason="stop"), "顶层必须是 JSON 对象"),
        (LLMResult(text='{"spec": []}', parsed={"spec": []}), "spec（model_type）"),
    ],
    ids=["truncated", "malformed-json", "wrong-root", "invalid-spec"],
)
async def test_spec_retry_explains_actual_output_failure(app, result, feedback) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend([result, *_design_queue()])
    client, project_id, leader = await _project_with_leader(app)
    try:
        session_id = await _seed_session(bench, project_id, leader, approved=True)
        response = await client.post(
            f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        await planning.wait_discussion_design(bench, run_id)
        assert bench.runs[run_id].artifacts["spec"] == SPEC
        assert bench.runs[run_id].artifacts["design_progress"]["status"] == "awaiting_confirmation"
        retry_input = json.loads(provider.calls[1]["messages"][-1]["content"])
        assert feedback in retry_input["validation_feedback"][0]
        assert "任务计划" not in retry_input["validation_feedback"][0]
        assert retry_input["approved_specification"] == "# 需求"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_repeated_truncated_spec_has_actionable_failure_without_design_call(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend([LLMResult(text='{"spec": {', finish_reason="length")] * 2)
    client, project_id, leader = await _project_with_leader(app)
    try:
        session_id = await _seed_session(bench, project_id, leader, approved=True)
        response = await client.post(
            f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
        )
        run_id = response.json()["run_id"]
        await planning.wait_discussion_design(bench, run_id)
        run = bench.runs[run_id]
        progress = run.artifacts["design_progress"]
        assert progress["status"] == "failed"
        assert progress["step"] == "spec"
        assert "输出上限" in progress["message"]
        assert "任务计划" not in progress["message"]
        assert "不能删除需求" in progress["message"]
        assert "spec" not in run.artifacts
        assert len(provider.calls) == 2
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_architect_string_lists_reach_review_and_design_gate(app) -> None:
    bench = app.state.workbench
    queue = _design_queue()
    design = queue[1]
    for module in design["modules"]:
        for field in ("sources", "provides", "depends_on", "data"):
            module[field] = ", ".join(module[field])
    for interface in design["interfaces"]:
        interface["consumers"] = ", ".join(interface["consumers"])
        for field in ("inputs", "outputs", "errors"):
            interface[field] = ""
    bench.gateway.provider.queue.extend(queue)
    client, project_id, leader = await _project_with_leader(app)
    try:
        session_id = await _seed_session(bench, project_id, leader, approved=True)
        response = await client.post(
            f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        await planning.wait_discussion_design(bench, run_id)
        run = bench.runs[run_id]
        assert run.artifacts["design"] == DESIGN
        assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
        assert run.gates[-1]["kind"] == "DESIGN基线确认"
        assert run.gates[-1]["status"] == "pending"
        assert len(run.artifacts["design_reviews"]) == 2
        assert len(bench.gateway.provider.calls) == 4
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_design_review_rewrite_with_named_interface_fields_reaches_gate(app) -> None:
    bench = app.state.workbench
    rewritten = copy.deepcopy(DESIGN)
    rewritten["interfaces"][0].update(
        inputs="month, category", outputs="records, total", errors="invalid_month, read_failed"
    )
    blocking_review = copy.deepcopy(REVIEW_ARCH)
    blocking_review["score"] = 3
    blocking_review["opinions"] = [{"text": "接口应补充输入输出契约。", "kind": "设计类", "blocking": True}]
    bench.gateway.provider.queue.extend([
        {"spec": copy.deepcopy(SPEC)}, copy.deepcopy(DESIGN),
        blocking_review, copy.deepcopy(REVIEW_QUALITY), rewritten,
        copy.deepcopy(REVIEW_ARCH), copy.deepcopy(REVIEW_QUALITY),
    ])
    client, project_id, leader = await _project_with_leader(app)
    try:
        session_id = await _seed_session(bench, project_id, leader, approved=True)
        response = await client.post(
            f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
        )
        run_id = response.json()["run_id"]
        await planning.wait_discussion_design(bench, run_id)
        run = bench.runs[run_id]
        assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
        assert run.gates[-1]["kind"] == "DESIGN基线确认"
        interface = run.artifacts["design"]["interfaces"][0]
        assert [field["name"] for field in interface["inputs"]] == ["month", "category"]
        assert [field["name"] for field in interface["outputs"]] == ["records", "total"]
        assert interface["errors"] == ["invalid_month", "read_failed"]
        assert len(bench.gateway.provider.calls) == 7
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_design_deadline_remains_failed_after_cancellation_resistant_response(app, monkeypatch) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(_design_queue())
    entered = asyncio.Event()
    release = asyncio.Event()
    original = provider.complete

    async def delayed(slot, messages, **kwargs):
        if kwargs.get("role") == "architect":
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
        return await original(slot, messages, **kwargs)

    monkeypatch.setattr(provider, "complete", delayed)
    monkeypatch.setattr(planning, "DESIGN_ATTEMPT_TIMEOUT_SECONDS", 0.5)
    client, project_id, leader = await _project_with_leader(app)
    try:
        session_id = await _seed_session(bench, project_id, leader, approved=True)
        response = await client.post(
            f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
        )
        run_id = response.json()["run_id"]
        await asyncio.wait_for(entered.wait(), 3)
        run = bench.runs[run_id]
        for _ in range(100):
            if run.artifacts["design_progress"]["status"] == "failed":
                break
            await asyncio.sleep(0.02)
        assert run.artifacts["design_progress"]["error_category"] == "timeout"
        release.set()
        await planning.wait_discussion_design(bench, run_id)
        assert run.artifacts["design_progress"]["error_category"] == "timeout"
        assert not run.gates
        assert "design" not in run.artifacts
    finally:
        release.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_invalid_design_is_readable_and_retries_same_run(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend([
        {"spec": copy.deepcopy(SPEC)},
        {"modules": "not-a-list"},
        {"interfaces": "not-a-list"},
    ])
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)

    response = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)

    run = bench.runs[run_id]
    progress = run.artifacts["design_progress"]
    assert progress["status"] == "failed"
    assert progress["error_category"] == "invalid_structure", progress
    assert progress["message"] == "模型输出未通过结构校验：interfaces (list_type)"
    assert not run.gates
    calls_after_failure = len(provider.calls)

    run_view = await client.get(f"/api/runs/{run_id}")
    workflow = run_view.json()["workflow"]
    assert workflow["stage"] == "blocked"
    assert workflow["blocked"][0]["code"] == "design_failed"
    assert workflow["design_progress"]["message"] == progress["message"]

    # A plain remount/refresh is an idempotent read, not a paid retry.
    reused = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert reused.status_code == 200
    assert reused.json()["started"] is False
    assert len(provider.calls) == calls_after_failure

    provider.queue.extend([copy.deepcopy(DESIGN), copy.deepcopy(REVIEW_ARCH), copy.deepcopy(REVIEW_QUALITY)])
    retry = await client.post(
        f"/api/discussion-sessions/{session_id}/design",
        headers={"X-Bot-Id": leader},
        json={"retry": True},
    )
    assert retry.status_code == 202, retry.text
    assert retry.json()["run_id"] == run_id
    assert retry.json()["attempt"] == 2
    await planning.wait_discussion_design(bench, run_id)

    assert list(bench.runs) == [run_id]
    assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
    assert run.gates[-1]["kind"] == "DESIGN基线确认"
    assert len(provider.calls) == calls_after_failure + 3


@pytest.mark.asyncio
async def test_package_planning_repairs_self_dependency_without_extra_generation(app, monkeypatch) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(_design_queue())
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)
    response = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader},
    )
    run_id = response.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]
    design_gate = run.gates[-1]
    baseline_spec = copy.deepcopy(run.artifacts["spec"])
    baseline_design = copy.deepcopy(run.artifacts["design"])
    # Exercise the per-package production branch while keeping all model calls offline.
    monkeypatch.setattr(planning, "_is_scripted", lambda _bench: False)
    bench.limits["plan"]["min_tasks_per_package"] = 1
    batches = []
    for index, task in enumerate(TASKS):
        card = copy.deepcopy(task)
        card["code"] = "L3" if index == 1 else "L1"
        card["depends_on"] = ["L3", "L3"] if index == 1 else []
        batches.append({"tasks": [card], "depends_on_packages": []})
    provider.queue.extend([{"work_packages": copy.deepcopy(PACKAGES)}, *batches])
    before = len(provider.calls)

    approved = await client.post(
        f"/api/gates/{design_gate['id']}/resolve", json={"decision": "approve", "payload": {}},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["gate"]["kind"] == "PLAN基线确认"
    assert len(provider.calls) == before + 4
    assert run.artifacts["spec"] == baseline_spec
    assert run.artifacts["design"] == baseline_design
    assert [task["code"] for task in run.artifacts["plan"]["tasks"]] == ["W1-01", "W2-01", "W3-01"]
    assert all(task["code"] not in task["depends_on"] for task in run.artifacts["plan"]["tasks"])
    detail = (await client.get(f"/api/runs/{run_id}")).json()
    assert detail["workflow"]["stage"] == "plan_pending"
    assert detail["workflow"]["design_approved"] is True
    assert not detail["workflow"]["plan_approved"]


@pytest.mark.asyncio
@pytest.mark.parametrize("repair_succeeds", [True, False])
async def test_package_acceptance_errors_reach_automatic_retry(app, monkeypatch, repair_succeeds) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(_design_queue())
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)
    response = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader},
    )
    run_id = response.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]
    baseline_spec = copy.deepcopy(run.artifacts["spec"])
    baseline_design = copy.deepcopy(run.artifacts["design"])
    monkeypatch.setattr(planning, "_is_scripted", lambda _bench: False)
    bench.limits["plan"]["min_tasks_per_package"] = 1
    batches = {}
    for package, task in zip(PACKAGES, TASKS):
        card = copy.deepcopy(task)
        card["code"] = "L1"
        card["depends_on"] = []
        card["acceptance"][0]["cmd"] = ["node", "--test", "tests/record.test.js"]
        card["write_set"] = [*card["write_set"], "tests/record.test.js"]
        batches[package["code"]] = {"tasks": [card], "depends_on_packages": []}
    bad = copy.deepcopy(batches["W1"])
    bad["tasks"][0]["acceptance"][0]["cmd"] = [
        "node", "-e", "const m=require('./src/record.js');if(!m.STORAGE_KEY)process.exit(1)",
    ]
    calls = []

    async def package_call(_bench, _session_id, _bot, messages, **_kwargs):
        material = json.loads(messages[-1]["content"])
        calls.append(material)
        if "package" not in material:
            data = {"work_packages": copy.deepcopy(PACKAGES)}
        else:
            code = material["package"]["code"]
            if code == "W1" and (not material["validation_feedback"] or not repair_succeeds):
                data = copy.deepcopy(bad)
            else:
                data = copy.deepcopy(batches[code])
        return LLMResult(text=json.dumps(data), parsed=data, finish_reason="stop")

    monkeypatch.setattr(planning, "_call", package_call)
    approved = await client.post(
        f"/api/gates/{run.gates[-1]['id']}/resolve", json={"decision": "approve", "payload": {}},
    )
    assert approved.status_code == 200, approved.text
    package_calls = [call for call in calls if "package" in call]
    w1_calls = [call for call in package_calls if call["package"]["code"] == "W1"]
    assert len(w1_calls) == 2
    assert w1_calls[0]["validation_feedback"] == []
    assert any("L1 验收命令不可执行" in error for error in w1_calls[1]["validation_feedback"])
    assert len(package_calls) == 4
    assert run.artifacts["spec"] == baseline_spec
    assert run.artifacts["design"] == baseline_design
    assert not run.tasks
    assert "PLAN" not in run.approved_baseline_hashes
    if repair_succeeds:
        assert approved.json()["gate"]["kind"] == "PLAN基线确认"
        assert run.artifacts["plan"]["tasks"][0]["acceptance"][0]["cmd"] == [
            "node", "--test", "tests/record.test.js",
        ]
        assert not any(gate["kind"] == "文档检查失败" for gate in run.gates)
    else:
        gate = approved.json()["gate"]
        assert gate["kind"] == "文档检查失败"
        assert gate["payload"]["retry"] == "plan"
        assert "工作包 W1" in gate["payload"]["errors"][0]
        assert not run.artifacts.get("plan")


@pytest.mark.asyncio
async def test_design_approval_then_plan_reaches_plan_pending(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(_design_queue() + _plan_queue())
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)

    design = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert design.status_code == 202, design.text
    run_id = design.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]
    design_gate = run.gates[-1]

    approved = await client.post(
        f"/api/gates/{design_gate['id']}/resolve", json={"decision": "approve", "payload": {}}
    )
    assert approved.status_code == 200, approved.text
    # DESIGN 批准直接接上 Leader 任务拆解（第 6 步），产出 PLAN 关卡。
    assert approved.json()["gate"]["kind"] == "PLAN基线确认"
    assert run.engine.current == "6"
    assert run.artifacts["baseline_DESIGN"] == "1.0"
    assert "DESIGN" in run.approved_baseline_hashes
    assert run.artifacts["plan"]["tasks"]
    outline_input = json.loads(provider.calls[4]["messages"][-1]["content"])
    assert set(outline_input["schema"]["properties"]) == {"work_packages"}
    assert outline_input["spec"] == SPEC
    assert outline_input["design"] == DESIGN

    run_view = await client.get(f"/api/runs/{run_id}")
    assert run_view.json()["workflow"]["stage"] == "plan_pending"
    assert run_view.json()["workflow"]["design_approved"] is True

    # /plan 幂等：已有计划时直接返回 run_id，不再消耗模型调用。
    calls_before = len(provider.calls)
    first = await client.post(
        f"/api/discussion-sessions/{session_id}/plan", headers={"X-Bot-Id": leader}
    )
    second = await client.post(
        f"/api/discussion-sessions/{session_id}/plan", headers={"X-Bot-Id": leader}
    )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["run_id"] == second.json()["run_id"] == run_id
    assert len(provider.calls) == calls_before

    session_view = await client.get(
        f"/api/discussion-sessions/{session_id}", headers={"X-Bot-Id": leader}
    )
    assert session_view.json()["workflow"]["run_id"] == run_id
    assert session_view.json()["workflow"]["stage"] == "plan_pending"
    listed = await client.get(
        f"/api/projects/{project_id}/discussion-sessions", headers={"X-Bot-Id": leader}
    )
    item = listed.json()["items"][0]
    assert item["workflow"]["design_approved"] is True


@pytest.mark.asyncio
async def test_failed_plan_requires_gate_retry_and_supersedes_old_failures(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(_design_queue() + [{"invalid": True}, {"invalid": True}])
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)

    design = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    run_id = design.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]
    approved = await client.post(
        f"/api/gates/{run.gates[-1]['id']}/resolve", json={"decision": "approve", "payload": {}}
    )
    assert approved.json()["gate"]["kind"] == "文档检查失败"
    first_failure = run.gates[-1]
    calls_before = len(provider.calls)

    for _ in range(2):
        repeated = await client.post(
            f"/api/discussion-sessions/{session_id}/plan", headers={"X-Bot-Id": leader}
        )
        assert repeated.status_code == 422
    assert len(provider.calls) == calls_before
    assert run.gates[-1] is first_failure

    provider.queue.extend([{"invalid": True}, {"invalid": True}])
    retried = await client.post(
        f"/api/gates/{first_failure['id']}/resolve",
        json={"decision": "approve", "payload": {}},
    )
    assert retried.json()["gate"]["kind"] == "文档检查失败"
    assert first_failure["status"] == "approved"
    legacy_failure = copy.deepcopy(run.gates[-1])
    legacy_failure["id"] = "legacy-duplicate"
    run.gates.insert(-1, legacy_failure)
    provider.queue.extend(_plan_queue())
    resolved = await client.post(
        f"/api/gates/{run.gates[-1]['id']}/resolve",
        json={"decision": "approve", "payload": {}},
    )
    assert resolved.json()["gate"]["kind"] == "PLAN基线确认"
    assert legacy_failure["status"] == "superseded"
    assert [gate["kind"] for gate in run.gates if gate["status"] == "pending"] == ["PLAN基线确认"]


@pytest.mark.asyncio
async def test_design_reject_rewrites_and_reopens_gate(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    rewritten = copy.deepcopy(DESIGN)
    rewritten["modules"][0]["responsibility"] = "返回空闲座位（含更新时间）"
    provider.queue.extend(
        _design_queue()
        + [rewritten, copy.deepcopy(REVIEW_ARCH), copy.deepcopy(REVIEW_QUALITY)]
    )
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)

    design = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert design.status_code == 202, design.text
    run_id = design.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]
    old_gate = run.gates[-1]

    rejected = await client.post(
        f"/api/gates/{old_gate['id']}/resolve",
        json={"decision": "reject", "payload": {"reason": "模块职责需补充更新时间"}},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "running"
    assert rejected.json()["attempt"] == 2
    await planning.wait_discussion_design(bench, run_id)
    new_gate = run.gates[-1]
    assert new_gate["kind"] == "DESIGN基线确认"
    assert new_gate["id"] != old_gate["id"]
    assert old_gate["status"] == "rejected"
    assert run.artifacts["design"]["modules"][0]["responsibility"] == "返回空闲座位（含更新时间）"
    assert run.engine.current == "5"


@pytest.mark.asyncio
async def test_design_rewrite_plain_poll_does_not_start_another_attempt(app, monkeypatch) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(_design_queue() + _design_queue()[1:])
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)
    started = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    run_id = started.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]

    entered = asyncio.Event()
    release = asyncio.Event()
    original = provider.complete

    async def delayed_rewrite(slot, messages, **kwargs):
        material = "\n".join(str(message.get("content") or "") for message in messages)
        if kwargs.get("role") == "architect" and "人工驳回" in material and not entered.is_set():
            entered.set()
            await release.wait()
        return await original(slot, messages, **kwargs)

    monkeypatch.setattr(provider, "complete", delayed_rewrite)
    rejected = await client.post(
        f"/api/gates/{run.gates[-1]['id']}/resolve",
        json={"decision": "reject", "payload": {"reason": "请重写"}},
    )
    assert rejected.status_code == 200
    await entered.wait()
    assert run.artifacts["design_attempt"] == 2
    calls = len(provider.calls)

    reused = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert reused.status_code == 200
    assert reused.json()["started"] is False
    assert run.artifacts["design_attempt"] == 2
    assert len(provider.calls) == calls

    release.set()
    await planning.wait_discussion_design(bench, run_id)
    assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
    assert run.gates[-1]["kind"] == "DESIGN基线确认"


@pytest.mark.asyncio
async def test_terminated_design_cannot_be_revived_by_late_provider_result(app, monkeypatch) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(_design_queue())
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)
    entered = asyncio.Event()
    release = asyncio.Event()
    original = provider.complete

    async def cancellation_resistant_architect(slot, messages, **kwargs):
        if kwargs.get("role") == "architect" and not entered.is_set():
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
        return await original(slot, messages, **kwargs)

    monkeypatch.setattr(provider, "complete", cancellation_resistant_architect)
    response = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    run_id = response.json()["run_id"]
    await entered.wait()
    run = bench.runs[run_id]

    bench.set_run_control(run, "terminate", confirm=True)
    assert run.status == "terminated"
    assert run.artifacts["design_progress"]["status"] == "failed"
    release.set()
    await planning.wait_discussion_design(bench, run_id)

    assert run.status == "terminated"
    assert "design" not in run.artifacts
    assert not run.gates
    assert len(provider.calls) == 2  # Leader SPEC + architect; no late dual review.


@pytest.mark.asyncio
async def test_late_change_request_evaluation_cannot_pollute_new_design_attempt(app, monkeypatch) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    demand = {
        "reviewer": "架构", "dimension": "架构一致性", "score": 1,
        "opinions": [{"text": "需要变更需求", "kind": "需求类", "blocking": True}],
    }
    provider.queue.extend([
        {"spec": copy.deepcopy(SPEC)}, copy.deepcopy(DESIGN), demand, copy.deepcopy(REVIEW_QUALITY),
        copy.deepcopy(DESIGN), copy.deepcopy(REVIEW_ARCH), copy.deepcopy(REVIEW_QUALITY),
    ])
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)
    entered = asyncio.Event()
    release = asyncio.Event()
    original = provider.complete

    async def delayed_evaluation(slot, messages, **kwargs):
        if kwargs.get("role") == "eval_value" and not entered.is_set():
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
        return await original(slot, messages, **kwargs)

    monkeypatch.setattr(provider, "complete", delayed_evaluation)
    response = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    run_id = response.json()["run_id"]
    await entered.wait()
    run = bench.runs[run_id]
    old_task = bench._discussion_design_tasks[run_id]

    retry = await client.post(
        f"/api/discussion-sessions/{session_id}/design",
        headers={"X-Bot-Id": leader}, json={"retry": True},
    )
    assert retry.status_code == 202
    await planning.wait_discussion_design(bench, run_id)
    assert run.artifacts["design_attempt"] == 2
    assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
    cr_count = len(run.crs)
    gate_ids = [gate["id"] for gate in run.gates]

    provider.queue.append({"dimension": "价值", "score": 5})
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await old_task

    assert len(run.crs) == cr_count
    assert [gate["id"] for gate in run.gates] == gate_ids
    assert run.artifacts["design_attempt"] == 2
    assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"


def _demand_review() -> dict:
    return {
        "reviewer": "架构", "dimension": "架构一致性", "score": 1,
        "opinions": [{"text": "需要变更需求", "kind": "需求类", "blocking": True}],
    }


def _eval_scores() -> list[dict]:
    return [
        {"dimension": "价值", "score": 5, "red_line": False, "blocking": False, "reason": "ok"},
        {"dimension": "影响", "score": 5, "red_line": False, "blocking": False, "reason": "ok"},
        {"dimension": "风险", "score": 5, "red_line": False, "blocking": False, "reason": "ok"},
    ]


@pytest.mark.asyncio
async def test_design_review_cr_sets_progress_blocked_until_resolved(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend([
        {"spec": copy.deepcopy(SPEC)}, copy.deepcopy(DESIGN), _demand_review(), copy.deepcopy(REVIEW_QUALITY),
        *_eval_scores(),
    ])
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)

    response = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)

    run = bench.runs[run_id]
    gate = run.gates[-1]
    progress = run.artifacts["design_progress"]
    assert gate["kind"] == "变更决定"
    assert gate["status"] == "pending"
    assert progress["status"] == "blocked"
    assert progress["error_category"] == "design_review_blocked"
    assert run.status == "waiting"

    reused = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert reused.status_code == 200
    assert reused.json()["started"] is False

    retry = await client.post(
        f"/api/discussion-sessions/{session_id}/design",
        headers={"X-Bot-Id": leader}, json={"retry": True},
    )
    assert retry.status_code == 200
    assert retry.json()["started"] is False
    assert run.artifacts["design_progress"]["status"] == "blocked"
    assert gate["status"] == "pending"


@pytest.mark.asyncio
async def test_approved_design_cr_rewrite_failure_is_visible_and_retryable(app, monkeypatch) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend([
        {"spec": copy.deepcopy(SPEC)}, copy.deepcopy(DESIGN), _demand_review(), copy.deepcopy(REVIEW_QUALITY),
        *_eval_scores(),
    ])
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)
    response = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader},
    )
    run_id = response.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]
    gate = run.gates[-1]
    hashes_before = dict(run.approved_baseline_hashes)
    spec_before = copy.deepcopy(run.artifacts["spec"])

    async def fail_rewrite(*args, **kwargs):
        return None, ["至少要有一个 P0 功能"]

    with monkeypatch.context() as patch:
        patch.setattr(bench, "_write_checked", fail_rewrite)
        approved = await client.post(
            f"/api/gates/{gate['id']}/resolve", json={"decision": "approve", "payload": {}},
        )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "rewrite_failed"
    assert gate["status"] == "approved"
    assert run.status == "stopped"
    assert run.artifacts["spec"] == spec_before
    assert run.approved_baseline_hashes == hashes_before
    assert not any(item["status"] == "pending" for item in run.gates)
    detail = (await client.get(f"/api/runs/{run_id}")).json()
    progress = detail["workflow"]["design_progress"]
    assert progress["status"] == "failed"
    assert progress["error_category"] == "design_review_cr_rewrite_failed"
    assert progress["errors"] == ["至少要有一个 P0 功能"]
    assert detail["workflow"]["design_approved"] is False
    saved = json.loads((bench.run_directory(run) / "snapshot.json").read_text(encoding="utf-8"))
    assert saved["crs"][-1]["status"] == "rewrite_failed"
    assert saved["crs"][-1]["errors"] == ["至少要有一个 P0 功能"]
    assert saved["artifacts"]["design_progress"] == progress

    reused = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader},
    )
    assert reused.status_code == 200
    assert reused.json()["started"] is False
    assert run.artifacts["design_attempt"] == 1
    provider.queue.extend([copy.deepcopy(DESIGN), copy.deepcopy(REVIEW_ARCH), copy.deepcopy(REVIEW_QUALITY)])
    retry = await client.post(
        f"/api/discussion-sessions/{session_id}/design",
        headers={"X-Bot-Id": leader}, json={"retry": True},
    )
    assert retry.status_code == 202, retry.text
    await planning.wait_discussion_design(bench, run_id)
    assert run.artifacts["design_attempt"] == 2
    assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
    assert run.gates[-1]["kind"] == "DESIGN基线确认"
    assert run.gates[-1]["status"] == "pending"


@pytest.mark.asyncio
async def test_rejected_design_review_cr_is_retryable(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend([
        {"spec": copy.deepcopy(SPEC)}, copy.deepcopy(DESIGN), _demand_review(), copy.deepcopy(REVIEW_QUALITY),
        *_eval_scores(),
    ])
    client, project_id, leader = await _project_with_leader(app)
    session_id = await _seed_session(bench, project_id, leader, approved=True)

    response = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]
    gate = run.gates[-1]
    assert gate["kind"] == "变更决定"

    rejected = await client.post(
        f"/api/gates/{gate['id']}/resolve",
        json={"decision": "reject", "payload": {"reason": "本次不改需求"}},
    )
    assert rejected.status_code == 200, rejected.text
    assert gate["status"] == "rejected"
    assert run.crs[-1]["status"] == "rejected"
    assert not any(item.get("status") == "pending" for item in run.gates)
    progress = run.artifacts["design_progress"]
    assert progress["status"] == "failed"
    assert progress["error_category"] == "design_review_cr_rejected"

    reused = await client.post(
        f"/api/discussion-sessions/{session_id}/design", headers={"X-Bot-Id": leader}
    )
    assert reused.status_code == 200
    assert reused.json()["started"] is False

    provider.queue.extend([copy.deepcopy(DESIGN), copy.deepcopy(REVIEW_ARCH), copy.deepcopy(REVIEW_QUALITY)])
    retry = await client.post(
        f"/api/discussion-sessions/{session_id}/design",
        headers={"X-Bot-Id": leader}, json={"retry": True},
    )
    assert retry.status_code == 202, retry.text
    assert retry.json()["started"] is True
    assert retry.json()["attempt"] == 2
    await planning.wait_discussion_design(bench, run_id)
    assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
    assert run.gates[-1]["kind"] == "DESIGN基线确认"
    assert run.gates[-1]["status"] == "pending"


def _cyclic_design() -> dict:
    design = copy.deepcopy(DESIGN)
    design["modules"] = [
        {
            "code": "M1",
            "name": "查询服务",
            "responsibility": "返回空闲座位",
            "sources": ["F1"],
            "provides": ["C1"],
            "depends_on": ["M2"],
            "data": [],
        },
        {
            "code": "M2",
            "name": "展示服务",
            "responsibility": "展示座位",
            "sources": ["F1"],
            "provides": ["C2"],
            "depends_on": ["M1"],
            "data": [],
        },
        {
            "code": "M3",
            "name": "无关模块",
            "responsibility": "提供日志",
            "sources": ["F1"],
            "provides": [],
            "depends_on": [],
            "data": [],
        },
    ]
    design["interfaces"] = [
        {
            "code": "C1",
            "provider": "M1",
            "consumers": ["M2"],
            "inputs": [],
            "outputs": [],
            "errors": [],
        },
        {
            "code": "C2",
            "provider": "M2",
            "consumers": ["M1"],
            "inputs": [],
            "outputs": [],
            "errors": [],
        },
    ]
    return design


def _fixed_design() -> dict:
    design = _cyclic_design()
    design["modules"][0]["depends_on"] = []
    return design


def _blocking_design_review(text: str) -> dict:
    review = copy.deepcopy(REVIEW_ARCH)
    review["score"] = 3
    review["opinions"] = [{"text": text, "kind": "设计类", "blocking": True}]
    return review


@pytest.mark.asyncio
async def test_program_cycle_rework_is_targeted_preserves_unrelated_and_rechecks(
    app,
) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(
        [
            {"spec": copy.deepcopy(SPEC)},
            _cyclic_design(),
            _fixed_design(),
            copy.deepcopy(REVIEW_ARCH),
            copy.deepcopy(REVIEW_QUALITY),
        ]
    )
    client, project_id, leader = await _project_with_leader(app)
    try:
        session_id = await _seed_session(bench, project_id, leader, approved=True)
        response = await client.post(
            f"/api/discussion-sessions/{session_id}/design",
            headers={"X-Bot-Id": leader},
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        await planning.wait_discussion_design(bench, run_id)
        run = bench.runs[run_id]
        assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
        assert run.artifacts["design_progress"]["rework_used"] == 1
        assert run.artifacts["design_progress"]["max_rewrites"] == 2
        assert run.gates[-1]["kind"] == "DESIGN基线确认"
        assert run.artifacts["design"]["modules"][2]["responsibility"] == "提供日志"
        assert run.artifacts["design_errors"] == []
        rework_text = provider.calls[2]["messages"][-1]["content"]
        assert "previous_design" in rework_text
        assert "related_modules" in rework_text
        assert "M1" in rework_text and "M2" in rework_text
        assert "must_preserve" in rework_text
        assert "M3" in rework_text
        assert "模块依赖成环" in rework_text
        rework_section = rework_text.split('<资料 name="rewrite">')[1].split("</资料>")[0]
        rewrite_payload = json.loads(rework_section)
        assert rewrite_payload["related_modules"] == ["M1", "M2"]
        assert {m["code"] for m in rewrite_payload["must_preserve"]["modules"]} == {"M3"}
        assert set(rewrite_payload["previous_design"]["modules"][0]) >= {
            "code",
            "responsibility",
            "sources",
            "depends_on",
        }
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_damaging_unrelated_module_is_rejected_and_next_rework_restores_it(
    app,
) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    damaged = _fixed_design()
    damaged["modules"][2]["responsibility"] = "提供日志并删除审计"
    provider.queue.extend(
        [
            {"spec": copy.deepcopy(SPEC)},
            _cyclic_design(),
            damaged,
            _fixed_design(),
            copy.deepcopy(REVIEW_ARCH),
            copy.deepcopy(REVIEW_QUALITY),
        ]
    )
    client, project_id, leader = await _project_with_leader(app)
    try:
        session_id = await _seed_session(bench, project_id, leader, approved=True)
        response = await client.post(
            f"/api/discussion-sessions/{session_id}/design",
            headers={"X-Bot-Id": leader},
        )
        run_id = response.json()["run_id"]
        await planning.wait_discussion_design(bench, run_id)
        run = bench.runs[run_id]
        assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
        assert run.artifacts["design_progress"]["rework_used"] == 2
        assert run.artifacts["design"]["modules"][2]["responsibility"] == "提供日志"
        second_rework = json.loads(
            provider.calls[3]["messages"][-1]["content"]
            .split('<资料 name="rewrite">')[1]
            .split("</资料>")[0]
        )
        assert any(
            "返修改动了无关模块: M3" in error
            for error in second_rework["errors"]
        )
        assert {m["code"] for m in second_rework["must_preserve"]["modules"]} == {"M3"}
        assert any(
            diagnostic["code"] == "rework_changed_unrelated_module"
            for diagnostic in second_rework["diagnostics"]
        )
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_rework_budget_is_shared_across_program_and_review_rewrites(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(
        [
            {"spec": copy.deepcopy(SPEC)},
            _cyclic_design(),
            _fixed_design(),
            _blocking_design_review("M1 的接口职责需要重写"),
            copy.deepcopy(REVIEW_QUALITY),
            _fixed_design(),
            _blocking_design_review("M1 的接口仍然不清晰"),
            copy.deepcopy(REVIEW_QUALITY),
        ]
    )
    client, project_id, leader = await _project_with_leader(app)
    try:
        session_id = await _seed_session(bench, project_id, leader, approved=True)
        response = await client.post(
            f"/api/discussion-sessions/{session_id}/design",
            headers={"X-Bot-Id": leader},
        )
        run_id = response.json()["run_id"]
        await planning.wait_discussion_design(bench, run_id)
        run = bench.runs[run_id]
        progress = run.artifacts["design_progress"]
        assert progress["status"] == "failed"
        assert progress["rework_used"] == 2
        assert progress["max_rewrites"] == 2
        assert "设计评审未通过" in progress["message"]
        assert provider.queue == []
        architect_calls = [
            call
            for call in provider.calls
            if "architect" in str(call.get("schema") or "")
            or "DesignDoc" in str(call.get("messages") or "")
        ]
        # The scripted provider stores the role only in messages for this fixture;
        # total call count proves the shared budget did not nest a third rewrite.
        assert len(provider.calls) == 8
        assert run.gates[-1]["kind"] == "文档检查失败"
        assert run.gates[-1]["payload"]["retry"] == "design"
        assert run.gates[-1]["payload"]["rework_used"] == 2
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_design_confirmation_requires_current_reviews_and_blocks_bypass(app) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(_design_queue())
    client, project_id, leader = await _project_with_leader(app)
    try:
        session_id = await _seed_session(bench, project_id, leader, approved=True)
        response = await client.post(
            f"/api/discussion-sessions/{session_id}/design",
            headers={"X-Bot-Id": leader},
        )
        run_id = response.json()["run_id"]
        await planning.wait_discussion_design(bench, run_id)
        run = bench.runs[run_id]
        gate = run.gates[-1]
        assert gate["kind"] == "DESIGN基线确认"

        # Direct plan admission is rejected while design is pending.
        premature_plan = await client.post(
            f"/api/discussion-sessions/{session_id}/plan",
            headers={"X-Bot-Id": leader},
        )
        assert premature_plan.status_code == 409
        assert premature_plan.json()["error_category"] == "design_not_approved"

        original_design = copy.deepcopy(run.artifacts["design"])
        run.artifacts["design"]["modules"][0]["responsibility"] = "被篡改的职责"
        tampered = await client.post(
            f"/api/gates/{gate['id']}/resolve",
            json={"decision": "approve", "payload": {}},
        )
        assert tampered.status_code == 400, tampered.text
        assert gate["status"] == "pending"
        assert "DESIGN" not in run.approved_baseline_hashes
        assert not any(item["kind"] == "PLAN基线确认" for item in run.gates)

        run.artifacts["design"] = original_design
        run.artifacts["design_review_pass"] = False
        failed_review = await client.post(
            f"/api/gates/{gate['id']}/resolve",
            json={"decision": "approve", "payload": {}},
        )
        assert failed_review.status_code == 400, failed_review.text
        assert gate["status"] == "pending"
        assert "DESIGN" not in run.approved_baseline_hashes

        run.artifacts["design_review_pass"] = True
        provider.queue.extend(_plan_queue())
        approved = await client.post(
            f"/api/gates/{gate['id']}/resolve",
            json={"decision": "approve", "payload": {}},
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["gate"]["kind"] == "PLAN基线确认"
        assert len([g for g in run.gates if g["kind"] == "DESIGN基线确认"]) == 1
        assert len([g for g in run.gates if g["kind"] == "PLAN基线确认"]) == 1
        repeated = await client.post(
            f"/api/gates/{gate['id']}/resolve",
            json={"decision": "approve", "payload": {}},
        )
        assert repeated.status_code == 400
        assert len([g for g in run.gates if g["kind"] == "PLAN基线确认"]) == 1
        assert run.tasks == {}
    finally:
        await client.aclose()


BOUNDED_SPEC = copy.deepcopy(SPEC)
BOUNDED_SPEC["features"][0]["sources"] = ["已批准的需求规格", "R-001"]
BOUNDED_SPEC["out_of_scope"] = [{"code": "X-001", "text": "首版不做社交"}]


@pytest.mark.asyncio
async def test_approved_requirement_boundary_is_passed_to_architect_and_both_reviewers(
    app,
) -> None:
    bench = app.state.workbench
    provider = bench.gateway.provider
    provider.queue.extend(
        [
            {"spec": copy.deepcopy(BOUNDED_SPEC)},
            copy.deepcopy(DESIGN),
            copy.deepcopy(REVIEW_ARCH),
            copy.deepcopy(REVIEW_QUALITY),
        ]
    )
    client, project_id, leader = await _project_with_leader(app)
    try:
        session = DiscussionSession(
            session_id="S-bounded",
            project_id=project_id,
            leader_bot_id=leader,
            participant_bot_ids=[leader],
            status="approved",
            current_round=1,
            budget=DiscussionBudget(),
            requirement_snapshot_hash="h" * 64,
            requirement_text="做一个自习座位系统，必须支持离线查看，首版不做社交。",
            decision_package=DecisionPackage(
                decision_id="D-bounded",
                session_id="S-bounded",
                requirement_snapshot_hash="h" * 64,
                proposal_ids=["p1"],
                dissent_items=[],
                hard_gate_summary={"coverage": True},
                body_md="# 已批准需求\n\n必须支持离线查看，首版不做社交。",
                sha256="e" * 64,
            ),
            protocol_version=2,
        )
        scope_payload = {
            "items": [
                {
                    "item_id": "R-001",
                    "kind": "R",
                    "text": "支持离线查看",
                    "source": {
                        "source_type": "user_original",
                        "source_id": "original",
                        "excerpt": "必须支持离线查看",
                    },
                },
                {
                    "item_id": "X-001",
                    "kind": "X",
                    "text": "首版不做社交",
                    "source": {
                        "source_type": "user_original",
                        "source_id": "original",
                        "excerpt": "首版不做社交",
                    },
                },
            ],
            "conditions": [],
        }
        scope = normalize_scope(
            scope_payload,
            previous=initial_scope(session),
            supplements=[],
            actor=leader,
        ).model_copy(update={"status": "adopted"})
        session.requirement_scope = scope
        session.scope_versions = [scope]
        session.adopted_scope_version = scope.version
        body_md = session.decision_package.body_md
        session.final_requirement_report = {
            "protocol_version": 2,
            "boundary_version": scope.version,
            "ready": True,
            "post_review_blocked": False,
            "decision_body_sha256": hashlib.sha256(
                body_md.encode("utf-8")
            ).hexdigest(),
            "items": [],
            "user_decisions": [],
            "blocking_item_ids": [],
            "scope_safety_issues": [],
        }
        async with bench.db_session() as db:
            await DiscussionSessionStore(db).create(session)
            await db.commit()

        response = await client.post(
            f"/api/discussion-sessions/{session.session_id}/design",
            headers={"X-Bot-Id": leader},
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        await planning.wait_discussion_design(bench, run_id)
        run = bench.runs[run_id]
        assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"
        spec_input = json.loads(
            provider.calls[0]["messages"][-1]["content"]
        )
        assert spec_input["approved_scope"]["boundary_version"] == scope.version
        assert spec_input["approved_scope"]["items"][0]["item_id"] == "R-001"
        for index in (1, 2, 3):
            content = provider.calls[index]["messages"][-1]["content"]
            assert '<资料 name="approved_specification">' in content
            assert "# 已批准需求" in content
            assert '<资料 name="approved_scope">' in content
            assert "R-001" in content and "X-001" in content
        gate = run.gates[-1]
        assert gate["payload"]["approved_decision_sha256"] == "e" * 64
        assert gate["payload"]["approved_scope_version"] == scope.version
    finally:
        await client.aclose()


def test_projection_designing_for_discussion_run_without_gates() -> None:
    run = RunState(id="R1", project_id="P1", idea="需求")
    run.artifacts["discussion_session_id"] = "S-1"
    run.artifacts["spec"] = copy.deepcopy(SPEC)
    projection = project_workflow_projection(run=run)
    assert projection.stage == "designing"
    assert projection.design_approved is False
