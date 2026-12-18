"""Leader planning v2: pipeline, validation, review, repair and approval gates."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

from app.agents.runtime import RoleRegistry
from app.discussion import planning, planning_v2
from app.discussion.models import DecisionPackage, DiscussionBudget, DiscussionSession
from app.discussion.session_store import DiscussionSessionStore
from app.execution.baseline import hash_artifact
from app.execution.run_profile import store_approved_baseline_hash
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.llm.types import LLMResult
from app.main import create_app
from app.schemas.docs import DesignDoc, SpecDoc
from app.services.runtime import RunState, Workbench
from app.settings import load_models, load_roles
from app.workflow.projection import project_workflow_projection

SPEC = {
    "chapters": ["用户与场景", "功能", "非功能需求", "还没定的问题", "附录"],
    "users": [{"name": "学生"}],
    "scenarios": [{"code": "S1", "title": "保存并重新查看"}],
    "features": [
        {
            "code": "F1",
            "kind": "功能",
            "title": "保存记录",
            "story": "学生保存记录后可以重新打开查看",
            "scenario": "S1",
            "priority": "P0",
            "impact": "避免重复填写",
            "acceptance": ["保存后显示成功提示", "重新打开仍看到已保存内容"],
            "manual": [False, False],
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
        {"code": "M1", "name": "记录存储", "responsibility": "保存和读取记录", "sources": ["F1"], "provides": ["C1"], "depends_on": [], "data": []},
        {"code": "M2", "name": "记录页面", "responsibility": "展示保存结果并重新打开读取", "sources": ["F1"], "provides": [], "depends_on": ["M1"], "data": []},
    ],
    "interfaces": [
        {"code": "C1", "provider": "M1", "consumers": ["M2"], "inputs": [], "outputs": [], "errors": []}
    ],
    "data": [],
    "decisions": [],
    "contingencies": [],
    "appendix": "",
}


def _wps():
    return [
        {"code": "W1", "title": "记录存储", "module": "M1", "summary": "保存和读取", "sources": ["F1"]},
        {"code": "W2", "title": "记录测试", "module": "M1", "summary": "验证保存和重读", "sources": ["F1"]},
        {"code": "W3", "title": "页面接通", "module": "M2", "summary": "页面读取记录", "sources": ["F1"]},
    ]


def _assignment(code: str, module_scope: str, acceptance: list[str], *, collaborators=None, depends=None, deliverables=None, write=None):
    return {
        "package_code": code,
        "scope": module_scope,
        "exclusions": [],
        "acceptance_indexes": acceptance,
        "collaborators": collaborators or [],
        "deliverables": deliverables or ["src/record.py"],
        "dependencies": depends or [],
        "write_ownership": write or ["src/record.py"],
        "completion_criteria": ["对应检查命令通过"],
        "complexity": "中",
        "complexity_reason": "包含实现与验证",
        "implementation_owner": code,
        "verification_owner": "W2",
        "integration_owner": "W3",
    }


def _understanding():
    return {
        "status": "ready",
        "goal": "学生保存记录后重新打开仍能看到已保存内容",
        "journeys": [
            {
                "role": "学生",
                "entry": "记录页面",
                "action": "保存并重新打开",
                "state_change": "记录写入存储并重新读取",
                "success_confirmation": "重新打开看到刚才保存的内容",
                "sources": ["F1"],
            }
        ],
        "coverage": [
            {
                "requirement_code": "F1",
                "acceptance_index": "AC-001",
                "observation": "保存后页面显示成功提示",
                "module": "M2",
                "interface": "C1",
                "verification": "页面行为检查",
                "evidence_location": "DESIGN M2",
            },
            {
                "requirement_code": "F1",
                "acceptance_index": "AC-002",
                "observation": "重新打开页面仍显示已保存内容",
                "module": "M2",
                "interface": "C1",
                "verification": "重新加载后核对存储读取",
                "evidence_location": "DESIGN M2/C1",
            },
        ],
        "exclusions": [],
        "unknowns": [],
        "blockers": [],
    }


def _strategy():
    return {
        "status": "ready",
        "baseline": {"project_state": "未知", "items": [], "notes": "未授权读取仓库，仓库内容未知"},
        "first_journey": {
            "start": "打开记录页面",
            "real_steps": ["输入内容并保存", "重新打开页面读取记录"],
            "observable_end": "重新打开看到已保存内容",
            "verification": "自动化测试并人工核对重新读取",
        },
        "contracts": [
            {
                "interface_code": "C1",
                "provider_module": "M1",
                "consumer_modules": ["M2"],
                "inputs": [],
                "outputs": [],
                "error_semantics": "存储失败时提示错误",
                "state_changes": "保存后记录持久化",
                "compatibility": "保持页面读取接口",
                "integration_evidence": "页面调用 C1 读取记录",
                "start_condition": "约定已确定即可开工",
            }
        ],
        "shared_resources": [],
        "dependencies": [
            {"provider": "M1", "deliverable": "记录存储模块 C1", "consumer": "M2", "waiting_reason": "页面接通依赖存储实现"}
        ],
        "risks": [
            {
                "risk": "重新打开读取失败",
                "trigger": "只实现保存提示未实现读取",
                "impact": "第二条验收无法通过",
                "earliest_verification": "W2 测试重新读取",
                "failure_handling": "返修存储读取并重测",
            }
        ],
        "verification": [
            {
                "acceptance_index": "AC-001",
                "evidence_kind": "模块行为",
                "environment": "pytest",
                "data_preparation": "准备一条记录",
                "expected_result": "出现成功提示",
                "error_detection": "断言失败",
                "preserved_behaviors": [],
            },
            {
                "acceptance_index": "AC-002",
                "evidence_kind": "完整用户操作",
                "environment": "pytest",
                "data_preparation": "保存后重新打开",
                "expected_result": "重新读取到已保存内容",
                "error_detection": "读取缺失或断言失败",
                "preserved_behaviors": [],
            },
        ],
        "blockers": [],
    }


def _packages(*, packages=None, assignments=None):
    return {
        "status": "ready",
        "blockers": [],
        "work_packages": packages or _wps(),
        "assignments": assignments
        or [
            _assignment("W1", "记录存储实现", ["AC-001", "AC-002"], collaborators=["W2", "W3"], deliverables=["src/record.py"], write=["src/record.py"]),
            _assignment("W2", "记录测试", [], collaborators=["W1"], depends=["W1"], deliverables=["tests/test_record.py"], write=["tests/test_record.py"]),
            _assignment("W3", "页面接通", [], collaborators=["W1"], depends=["W1"], deliverables=["src/app.py"], write=["src/app.py"]),
        ],
    }


def _task(code, kind, module, write, outputs, *, deps=None, inputs=None, criterion="AC-001；AC-002", cmd=None):
    return {
        "code": code,
        "title": f"{kind} {code}",
        "parent": "",
        "kind": kind,
        "module": module,
        "sources": ["F1"],
        "description": f"实现并验证 {code}",
        "inputs": inputs or [],
        "write_set": [write],
        "outputs": [outputs],
        "acceptance": [
            {
                "cmd": cmd or ["node", "--check", write],
                "pass_criteria": "行为检查通过",
                "from_criterion": criterion,
            }
        ],
        "depends_on": deps or [],
        "points": 1,
        "priority": "P0",
        "role": "tester" if kind == "test" else "coder",
    }


def _task_outputs():
    return {
        "W1": {
            "status": "ready",
            "blockers": [],
            "tasks": [
                _task("L1", "impl", "M1", "src/record.py", "src/record.py"),
            ],
            "depends_on_packages": [],
            "handoffs": [
                {
                    "artifact": "src/record.py",
                    "task_code": "L1",
                    "direction": "provide",
                    "other_package": "W2",
                    "evidence": "src/record.py 由 W1 L1 产出",
                },
                {
                    "artifact": "C1",
                    "task_code": "L1",
                    "direction": "provide",
                    "other_package": "W3",
                    "evidence": "接口 C1 由存储实现提供",
                },
            ],
        },
        "W2": {
            "status": "ready",
            "blockers": [],
            "tasks": [
                _task(
                    "L1",
                    "test",
                    "M1",
                    "tests/test_record.py",
                    "tests/test_record.py",
                    inputs=["src/record.py"],
                    cmd=["python", "-m", "pytest", "-q", "tests/test_record.py"],
                ),
            ],
            "depends_on_packages": [],
            "handoffs": [
                {
                    "artifact": "src/record.py",
                    "task_code": "L1",
                    "direction": "consume",
                    "other_package": "W1",
                    "evidence": "测试消费 W1 产出的 src/record.py",
                }
            ],
        },
        "W3": {
            "status": "ready",
            "blockers": [],
            "tasks": [
                _task(
                    "L1",
                    "integration",
                    "M2",
                    "src/app.py",
                    "src/app.py",
                    inputs=["C1"],
                )
            ],
            "depends_on_packages": [],
            "handoffs": [
                {
                    "artifact": "C1",
                    "task_code": "L1",
                    "direction": "consume",
                    "other_package": "W1",
                    "evidence": "页面消费 C1",
                }
            ],
        },
    }


_PRODUCT_ACCEPTANCE_TEXT = {
    "AC-001": "保存后显示成功提示",
    "AC-002": "重新打开仍看到已保存内容",
}


def _product_coverage(
    acceptance_index="AC-001",
    *,
    requirement_code="F1",
    status="完整",
    manual=False,
    implementation=None,
    verification=None,
    manual_steps=None,
    criterion=None,
    basis=None,
    expected=None,
):
    complete = status == "完整"
    criterion_text = criterion or _PRODUCT_ACCEPTANCE_TEXT.get(acceptance_index, "验收标准")
    return {
        "acceptance_index": acceptance_index,
        "requirement_code": requirement_code,
        "acceptance_criterion": criterion_text,
        "status": status,
        "implementation_task_codes": (
            implementation if implementation is not None else (["W1-01", "W3-01"] if complete else [])
        ),
        "verification_task_codes": (
            verification if verification is not None else (["W2-01"] if complete else [])
        ),
        "manual_verification_steps": (
            manual_steps
            if manual_steps is not None
            else (
                ["保存后重新打开页面，核对成功提示与已保存内容"]
                if complete
                else []
            )
        ),
        "judgment_basis": basis
        or (
            f"核对 {acceptance_index} 的实现任务与验证任务是否覆盖「{criterion_text}」"
            if complete
            else f"逐项检查 {acceptance_index} 的任务与断言，当前覆盖仍不完整"
        ),
        "expected_verification_result": expected
        or (
            f"运行验证任务能够观察并断言「{criterion_text}」"
            if complete
            else f"补齐后能够观察并验证「{criterion_text}」"
        ),
        "task_codes": list(
            (implementation if implementation is not None else (["W1-01", "W3-01"] if complete else []))
            + (verification if verification is not None else (["W2-01"] if complete else []))
        ),
        "evidence": f"{acceptance_index} 任务图与验收断言",
        "notes": "",
    }


def _product_review(plan_version=1, verdict="pass", findings=None, coverage=None):
    return {
        "plan_version": plan_version,
        "verdict": verdict,
        "coverage": coverage
        or [_product_coverage("AC-001"), _product_coverage("AC-002")],
        "findings": findings or [],
    }


def _technical_coverage(
    category,
    check_object,
    basis,
    conclusion="通过",
    task_codes=None,
    *,
    applicable=True,
    reason="",
):
    return {
        "category": category,
        "check_object": check_object,
        "basis": basis,
        "conclusion": conclusion,
        "task_codes": task_codes or [],
        "applicable": applicable,
        "not_applicable_reason": reason,
    }


def _technical_review(plan_version=1, verdict="pass", findings=None, coverage=None):
    return {
        "plan_version": plan_version,
        "verdict": verdict,
        "coverage": coverage
        or [
            _technical_coverage(
                "关键依赖",
                "W2-01 消费 W1-01 的 src/record.py",
                "handoff 与任务依赖一致，前置生产任务存在",
                task_codes=["W1-01", "W2-01"],
            ),
            _technical_coverage(
                "共享资源",
                "W1-01、W2-01、W3-01 的写入范围",
                "write_set 无未串行重叠，现有包依赖可避免写冲突",
                task_codes=["W1-01", "W2-01", "W3-01"],
            ),
            _technical_coverage(
                "接口一致性",
                "C1 记录读写接口",
                "DESIGN C1 与 W1-01 提供、W3-01 消费字段与错误语义一致",
                task_codes=["W1-01", "W3-01"],
            ),
            _technical_coverage(
                "验收可执行性",
                "W2-01、W3-01 的验收命令与输入文件",
                "验收命令只引用自身或上游已产出文件，断言覆盖真实结果",
                task_codes=["W2-01", "W3-01"],
            ),
            _technical_coverage(
                "集成与交付路径",
                "src/record.py 到 src/app.py 的交付链路",
                "输出路径与 handoff 覆盖最终页面集成和重新读取路径",
                task_codes=["W1-01", "W3-01"],
            ),
        ],
        "findings": findings or [],
    }


class V2Provider(ScriptedProvider):
    """Route scripted replies by planning stage/package without global order coupling."""

    def __init__(self, responses: dict[str, list[dict]]):
        super().__init__()
        self.responses = {key: list(value) for key, value in responses.items()}
        self.seen: list[dict] = []

    def next_item(self, slot, messages, **kwargs):
        operation = kwargs.get("discussion_operation", "")
        material_text = messages[-1]["content"] if messages else "{}"
        try:
            material = json.loads(material_text)
        except Exception:  # noqa: BLE001
            material = {}
        key = operation
        if operation == "planning_v2_tasks":
            package = (material.get("package") or {}).get("code")
            key = f"{operation}:{package}"
        self.seen.append(
            {
                "operation": operation,
                "key": key,
                "slot": slot,
                "system": messages[0]["content"] if messages else "",
                "material": material,
            }
        )
        queue = self.responses.get(key)
        if queue is None:
            if self.queue:
                return super().next_item(slot, messages, **kwargs)
            raise AssertionError(f"no scripted response for {key}: {list(self.responses)}")
        item = queue[0] if len(queue) == 1 else queue.pop(0)
        if callable(item) and not isinstance(item, dict):
            item = item(self, material)
        if isinstance(item, Exception):
            return item
        return copy.deepcopy(item)


def _app(tmp_path, responses):
    app = create_app()
    provider = V2Provider(responses)
    bench = Workbench(Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path)
    app.state.workbench = bench
    return app, bench, provider


def _bot_body(name: str, role_template: str = "backend") -> dict:
    return {
        "display_name": name,
        "role_template": role_template,
        "provider_ref": "dashscope",
        "model": "qwen-plus",
        "slot": "coder",
        "secret_ref": "DASHSCOPE_API_KEY",
    }


async def _seed_planning_v2(app, bench, *, spec=None, design=None, planning_version=2, with_reviewers=True):
    from httpx import ASGITransport, AsyncClient

    client = AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")
    project_id = bench.create_project("P1")["id"]
    leader = (await client.post("/api/bots", json=_bot_body("Leader", "leader"))).json()["bot_id"]
    members: list[tuple[str, bool]] = [(leader, True)]
    participants = [leader]
    if with_reviewers:
        pm = (await client.post("/api/bots", json=_bot_body("产品经理", "pm"))).json()["bot_id"]
        backend = (await client.post("/api/bots", json=_bot_body("后端", "backend"))).json()["bot_id"]
        members.extend([(pm, False), (backend, False)])
        participants.extend([pm, backend])
    for bot_id, is_leader in members:
        await client.post(
            f"/api/projects/{project_id}/memberships",
            json={"bot_id": bot_id, "role_in_project": "dev", "is_leader": is_leader},
        )
    session = DiscussionSession(
        session_id="S-v2",
        project_id=project_id,
        leader_bot_id=leader,
        participant_bot_ids=participants,
        status="approved",
        current_round=1,
        budget=DiscussionBudget(),
        requirement_snapshot_hash="h" * 64,
        requirement_text="学生保存记录后可以重新打开查看",
        decision_package=DecisionPackage(
            decision_id="D-v2",
            session_id="S-v2",
            requirement_snapshot_hash="h" * 64,
            proposal_ids=["p1"],
            dissent_items=[],
            hard_gate_summary={"coverage": True},
            body_md="# 已批准需求\n\n学生保存记录后可以重新打开查看。",
            sha256="d" * 64,
        ),
        protocol_version=1,
        planning_version=planning_version,
    )
    async with bench.db_session() as db:
        await DiscussionSessionStore(db).create(session)
        await db.commit()
    run_id = planning.run_id_for(session.session_id)
    run = bench.create_discussion_design_run(session, None, run_id)
    run.artifacts["spec"] = copy.deepcopy(spec or SPEC)
    run.artifacts["design"] = copy.deepcopy(design or DESIGN)
    run.artifacts["baseline_SPEC"] = "1.0"
    store_approved_baseline_hash(run, "DESIGN", hash_artifact(run.artifacts["design"]))
    run.engine.current = "6"
    return client, session, run


def _normal_responses():
    return {
        "planning_v2_understanding": [_understanding()],
        "planning_v2_strategy": [_strategy()],
        "planning_v2_packages": [_packages()],
        "planning_v2_tasks:W1": [_task_outputs()["W1"]],
        "planning_v2_tasks:W2": [_task_outputs()["W2"]],
        "planning_v2_tasks:W3": [_task_outputs()["W3"]],
        "planning_v2_06_product": [_product_review()],
        "planning_v2_07_technical": [_technical_review()],
    }


@pytest.mark.asyncio
async def test_acceptance_two_criteria_product_review_catches_missing_reopen_and_repair(tmp_path) -> None:
    responses = _normal_responses()
    old_outputs = _task_outputs()
    old_w2 = copy.deepcopy(old_outputs["W2"])
    old_w2["tasks"][0]["description"] = "只验证保存后的成功提示"
    old_w2["tasks"][0]["acceptance"][0]["pass_criteria"] = "断言出现保存成功提示"
    new_w2 = copy.deepcopy(old_outputs["W2"])
    new_w2["tasks"][0]["description"] = "验证保存成功并重新打开读取已保存内容"
    new_w2["tasks"][0]["acceptance"][0]["pass_criteria"] = "断言保存成功且重新读取到刚才保存的内容"
    responses["planning_v2_tasks:W2"] = [old_w2, new_w2]
    partial_review = _product_review(
        verdict="revise",
        findings=[
            {
                "id": "P1",
                "severity": "blocking",
                "source": "批准需求 F1 第二条验收标准",
                "task_location": "W2-01",
                "counterexample": "测试只断言出现保存成功提示；若记录只存在内存，重新打开读不到仍会通过",
                "impact": "重新打开仍看到已保存内容这一验收未被验证",
                "minimal_fix": "在 W2-01 增加重新打开并读取已保存内容的断言",
                "recheck": "重新运行更新后的测试并确认读取断言失败于旧实现",
            }
        ],
        coverage=[
            _product_coverage("AC-001"),
            _product_coverage(
                "AC-002",
                status="缺失",
                basis="W2-01 只断言出现保存成功提示，未验证重新打开读取已保存内容",
                expected="重新打开后读取并显示刚才保存的内容",
            ),
        ],
    )
    responses["planning_v2_06_product"] = [partial_review, _product_review(plan_version=2)]
    responses["planning_v2_07_technical"] = [_technical_review(plan_version=1), _technical_review(plan_version=2)]
    responses["planning_v2_repair"] = [
        {
            "base_version": 1,
            "status": "ready",
            "resolutions": [
                {
                    "opinion_id": "PR-001",
                    "disposition": "拟修复",
                    "rationale": "第二条验收需要重新读取断言",
                    "evidence": "批准需求 F1 第二条",
                }
            ],
            "restart_stage": "05",
            "affected_packages": ["W2"],
            "changes": [
                {
                    "object_id": "W2-01",
                    "original_issue": "只验证成功提示",
                    "change_requirement": "增加重新打开读取已保存内容的断言",
                    "must_keep": ["AC-001 保存成功提示断言"],
                }
            ],
            "rechecks": [
                {"opinion_id": "PR-001", "check": "更新 W2 测试断言重新读取", "expected": "旧实现失败，新实现通过"}
            ],
            "blockers": [],
        }
    ]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("message")
        assert state["current_plan_version"] == 2
        assert state["repair_round"] == 1
        assert state["final_plan_version"] == 2
        repair_call = next(item for item in provider.seen if item["key"] == "planning_v2_repair")
        assert repair_call["material"]["product_review"]["findings"][0]["id"] == "PR-001"
        assert repair_call["material"]["allowed_modification_scope"]["can_delete_requirements"] is False
        scope = repair_call["material"]["allowed_modification_scope"]
        assert scope["status_rule"] and "status=ready" in scope["status_rule"]
        assert "status=blocked" in scope["status_rule"]
        assert any("write_set" in item or "验收" in item for item in scope["fixable_without_human"])
        assert any("业务" in item or "授权" in item for item in scope["must_escalate_when"])
        # Reviewer contexts are independent: no product reply in technical material.
        tech_call = next(item for item in provider.seen if item["key"] == "planning_v2_07_technical")
        assert "product_review" not in tech_call["material"]
        assert "PR-001" not in json.dumps(tech_call["material"], ensure_ascii=False)
        diff = state["versions"]["2"]["repair_diff"]
        assert diff["from_version"] == 1 and diff["to_version"] == 2
        assert any(item["task_code"] == "W2-01" for item in diff["modified_tasks"])
        assert run.artifacts["plan"]["tasks"][1]["description"] == "验证保存成功并重新打开读取已保存内容"
        # Targeted repair only regenerates directly affected W2; unaffected
        # W1/W3 reuse their completed package outputs without model calls.
        task_calls = {key: [item for item in provider.seen if item["key"] == key] for key in (
            "planning_v2_tasks:W1", "planning_v2_tasks:W2", "planning_v2_tasks:W3"
        )}
        assert len(task_calls["planning_v2_tasks:W1"]) == 1, [len(v) for v in task_calls.values()]
        assert len(task_calls["planning_v2_tasks:W2"]) == 2, [len(v) for v in task_calls.values()]
        assert len(task_calls["planning_v2_tasks:W3"]) == 1, [len(v) for v in task_calls.values()]
        assert "repair_instruction" in task_calls["planning_v2_tasks:W2"][-1]["material"]
        assert "repair_instruction" not in task_calls["planning_v2_tasks:W1"][0]["material"]
        assert len([item for item in provider.seen if item["key"] == "planning_v2_06_product"]) == 2
        assert len([item for item in provider.seen if item["key"] == "planning_v2_07_technical"]) == 2
        assert run.tasks == {}
        gate = run.gates[-1]
        assert gate["kind"] == "PLAN基线确认" and gate["status"] == "pending"
        assert gate["payload"]["plan_version"] == 2
        assert gate["payload"]["planning_v2"]["reviews"]["product"]["plan_version"] == 2
        assert gate["payload"]["planning_v2"]["reviews"]["technical"]["plan_version"] == 2
        # Prompt 02 pre-allocated stable acceptance indexes separate from sources.
        index = state["acceptance_index"]
        assert [row["index"] for row in index] == ["AC-001", "AC-002"]
        assert index[1]["requirement_code"] == "F1"
        assert index[1]["original_seq"] == 2
        assert index[1]["text"] == "重新打开仍看到已保存内容"
        assert index[1]["approved_version"]["decision_sha256"] == "d" * 64
        assert "AC-001" not in SPEC["features"][0]["sources"]
    finally:
        await client.aclose()


def _authorized_strategy():
    strategy = _strategy()
    strategy["baseline"] = {
        "project_state": "已有",
        "items": [
            {
                "item": "src/auth/login.py 登录模块",
                "category": "模块",
                "evidence": "src/auth/login.py: 已实现登录模块 login()",
                "disposition": "可直接复用",
            }
        ],
        "notes": "授权证据显示已有登录模块，应复用并验证",
    }
    return strategy


def _authorized_task_outputs():
    outputs = _task_outputs()
    outputs["W1"]["tasks"] = [
        _task(
            "L1",
            "impl",
            "M1",
            "src/auth/login.py",
            "src/auth/login.py",
            inputs=[],
        ) | {
            "title": "复用已有登录模块",
            "description": "复用授权证据中已有的登录模块并适配记录保存，不重复搭建登录",
            "acceptance": [
                {
                    "cmd": ["node", "--check", "src/auth/login.py"],
                    "pass_criteria": "复用登录模块并保留原登录行为，记录保存可用",
                    "from_criterion": "AC-001；AC-002",
                }
            ],
        }
    ]
    outputs["W1"]["handoffs"][0]["artifact"] = "src/auth/login.py"
    outputs["W1"]["handoffs"][0]["evidence"] = "src/auth/login.py 由 W1 L1 适配"
    outputs["W2"]["tasks"][0] = _task(
        "L1",
        "test",
        "M1",
        "tests/test_login.py",
        "tests/test_login.py",
        inputs=["src/auth/login.py"],
        cmd=["python", "-m", "pytest", "-q", "tests/test_login.py"],
    ) | {
        "title": "验证已有登录模块被复用",
        "description": "验证登录模块被复用且保存后可重新读取",
    }
    outputs["W2"]["handoffs"][0]["artifact"] = "src/auth/login.py"
    outputs["W3"]["tasks"][0]["description"] = "接通复用后的登录模块与记录页面"
    return outputs


@pytest.mark.asyncio
async def test_existing_project_only_uses_authorized_evidence_and_reuses_login_module(tmp_path) -> None:
    outputs = _authorized_task_outputs()
    responses = _normal_responses()
    responses["planning_v2_strategy"] = [_authorized_strategy()]
    responses["planning_v2_packages"] = [
        _packages(
            assignments=[
                _assignment(
                    "W1",
                    "记录存储实现",
                    ["AC-001", "AC-002"],
                    collaborators=["W2", "W3"],
                    deliverables=["src/auth/login.py"],
                    write=["src/auth/login.py"],
                ),
                _assignment(
                    "W2",
                    "记录测试",
                    [],
                    collaborators=["W1"],
                    depends=["W1"],
                    deliverables=["tests/test_login.py"],
                    write=["tests/test_login.py"],
                ),
                _assignment(
                    "W3",
                    "页面接通",
                    [],
                    collaborators=["W1"],
                    depends=["W1"],
                    deliverables=["src/app.py"],
                    write=["src/app.py"],
                ),
            ]
        )
    ]
    for code in ("W1", "W2", "W3"):
        responses[f"planning_v2_tasks:{code}"] = [outputs[code]]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        run.artifacts["authorized_repo_evidence"] = {
            "authorized": True,
            "version": "evidence-v1",
            "files": ["src/auth/login.py"],
            "evidence": [
                {"path": "src/auth/login.py", "content": "已实现登录模块 login()，后续功能复用该模块"}
            ],
        }
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("message")
        strategy_call = next(item for item in provider.seen if item["key"] == "planning_v2_strategy")
        assert strategy_call["material"]["repository_evidence"]["status"] == "authorized"
        assert "src/auth/login.py" in " ".join(strategy_call["material"]["repository_evidence"]["files"])
        assert "login" in json.dumps(strategy_call["material"]["repository_evidence"], ensure_ascii=False)
        task_call = next(item for item in provider.seen if item["key"] == "planning_v2_tasks:W1")
        assert task_call["material"]["repository_evidence"]["authorized"] is True
        tasks = run.artifacts["plan"]["tasks"]
        assert any("src/auth/login.py" in task["write_set"] for task in tasks)
        assert not any(
            task["kind"] in {"scaffold", "stub"} and "src/auth/login.py" in task["write_set"]
            for task in tasks
        )
        assert run.artifacts["planning_v2"]["manifest"]["authorized_repo_evidence_version"] == "evidence-v1"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_repository_analysis_authorization_flow_persists_and_fuels_planning(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, _normal_responses())
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        from pathlib import Path

        repo = Path(bench.projects[session.project_id]["repo_path"])
        (repo / "src").mkdir(exist_ok=True)
        (repo / "src" / "auth.py").write_text("def login(): return True", encoding="utf-8")
        headers = {"X-Bot-Id": session.leader_bot_id}
        url = f"/api/discussion-sessions/{session.session_id}/repository-analysis-authorization"
        policy_resp = await client.get(url, headers=headers)
        assert policy_resp.status_code == 200, policy_resp.text
        payload = policy_resp.json()
        assert payload["policy"]["question"] == "是否允许 Leader 只读分析当前项目？"
        assert {"项目目录结构", "技术栈/依赖", "相关业务模块", "接口定义", "测试配置"} <= set(
            payload["policy"]["included_scope"]
        )
        assert {"密钥", "敏感配置", "无关私有文件"} <= set(payload["policy"]["excluded_scope"])
        assert payload["authorization"]["authorized"] is False

        auth_resp = await client.post(
            url,
            headers=headers,
            json={"authorized": True, "reason": "复用现有登录模块"},
        )
        assert auth_resp.status_code == 200, auth_resp.text
        authorization = auth_resp.json()["authorization"]
        assert authorization["authorized"] is True
        assert authorization["authorized_by"] == session.leader_bot_id
        assert authorization["question"] == "是否允许 Leader 只读分析当前项目？"
        assert authorization["included_scope"] == payload["policy"]["included_scope"]
        assert authorization["excluded_scope"] == payload["policy"]["excluded_scope"]
        assert authorization["scope_version"]

        async with bench.db_session() as db:
            stored = await DiscussionSessionStore(db).get(session.session_id)
        assert stored.repository_analysis_authorization["authorized"] is True

        await planning.prepare_run(bench, stored)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state.get("message")
        strategy_call = next(item for item in provider.seen if item["key"] == "planning_v2_strategy")
        evidence = strategy_call["material"]["repository_evidence"]
        assert evidence["status"] == "authorized" and evidence["authorized"] is True
        assert "src/auth.py" in evidence["files"]
        assert "login" in json.dumps(evidence["evidence"], ensure_ascii=False)
        assert evidence["authorization"]["authorized_by"] == session.leader_bot_id
        assert evidence["authorization"]["scope_version"] == authorization["scope_version"]
        assert state["manifest"]["authorized_repo_evidence_authorized"] is True
        assert state["manifest"]["authorized_repo_evidence_version"] != "unknown:unauthorized"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_unauthorized_existing_project_is_unknown_and_cannot_claim_empty_repo(tmp_path, monkeypatch) -> None:
    invalid_strategy = _strategy()
    invalid_strategy["baseline"] = {
        "project_state": "新建",
        "items": [{"item": "空项目", "category": "其他", "evidence": "仓库为空，没有已有代码", "disposition": "需新建"}],
        "notes": "",
    }
    responses = _normal_responses()
    responses["planning_v2_strategy"] = [invalid_strategy]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    from app.discussion import planning_v2 as module

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("unauthorized repository must not be read")

    monkeypatch.setattr(module, "source_evidence", forbidden)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] != "passed"
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        strategy_calls = [item for item in provider.seen if item["key"] == "planning_v2_strategy"]
        assert strategy_calls
        evidence = strategy_calls[0]["material"]["repository_evidence"]
        assert evidence["status"] == "unknown" and evidence["authorized"] is False
        assert "未授权" in evidence["note"]
        assert any(
            "未授权" in error or "仓库为空" in error or "baseline" in error
            for error in state.get("errors", [])
        )
    finally:
        await client.aclose()


def _v2_task(code: str, path: str, *, module: str = "M1", kind: str = "impl", deps=None, criterion: str = "AC-001"):
    return {
        "code": code,
        "title": f"{kind} {code} {path}",
        "parent": "",
        "kind": kind,
        "module": module,
        "sources": ["F1"],
        "description": f"实现 {path}",
        "inputs": [],
        "write_set": [path],
        "outputs": [path],
        "acceptance": [
            {
                "cmd": ["node", "--check", path],
                "pass_criteria": "检查通过",
                "from_criterion": criterion,
            }
        ],
        "depends_on": deps or [],
        "points": 1,
        "priority": "P0",
        "role": "tester" if kind == "test" else "coder",
    }


def test_dynamic_split_counts_empty_truncation_budget_and_legacy_compatibility() -> None:
    from app.discussion.planning import PackageTaskBatch, _prepare_package_tasks
    from app.schemas.docs import TaskCard, WorkPackage

    spec = SpecDoc.model_validate(SPEC)
    design = DesignDoc.model_validate(DESIGN)
    index = planning_v2.build_acceptance_index(spec, DiscussionSession(
        session_id="S", project_id="P", leader_bot_id="L", participant_bot_ids=["L"],
        status="approved", current_round=1, budget=DiscussionBudget(),
        requirement_snapshot_hash="h", decision_package=DecisionPackage(
            decision_id="D", session_id="S", requirement_snapshot_hash="h",
            proposal_ids=[], dissent_items=[], hard_gate_summary={}, body_md="# req", sha256="d",
        ),
    ))
    package_a = WorkPackage(code="W1", title="A", module="M1", summary="a", sources=["F1"])
    package_b = WorkPackage(code="W2", title="B", module="M1", summary="b", sources=["F1"])
    all_packages = [
        package_a,
        package_b,
        WorkPackage(code="W3", title="C", module="M2", summary="c", sources=["F1"]),
    ]

    def output(code: str, count: int) -> planning_v2.PackageTasksOutput:
        return planning_v2.PackageTasksOutput.model_validate(
            {
                "status": "ready",
                "blockers": [],
                "tasks": [_v2_task(f"L{i}", f"src/{code}_{i}.py") for i in range(1, count + 1)],
                "depends_on_packages": [],
                "handoffs": [],
            }
        )

    errors_a = planning_v2.validate_package_tasks(
        package_a, output("a", 2), all_packages=all_packages, spec=spec, design=design,
        acceptance_index=index, extra_sources=set(), min_tasks=1, max_tasks=25,
    )
    assert errors_a == []
    errors_b = planning_v2.validate_package_tasks(
        package_b, output("b", 13), all_packages=all_packages, spec=spec, design=design,
        acceptance_index=index, extra_sources=set(), min_tasks=1, max_tasks=25,
    )
    assert errors_b == []
    # V2 removes the old minimum of 10 and any fixed target count; empty fails.
    empty_errors = planning_v2.validate_package_tasks(
        package_a, output("e", 0), all_packages=all_packages, spec=spec, design=design,
        acceptance_index=index, extra_sources=set(), min_tasks=1, max_tasks=25,
    )
    assert any("至少需要 1" in error for error in empty_errors)
    over_batch = planning_v2.validate_package_tasks(
        package_b, output("o", 26), all_packages=all_packages, spec=spec, design=design,
        acceptance_index=index, extra_sources=set(), min_tasks=1, max_tasks=25,
    )
    assert any("单批上限" in error and "blocked" in error for error in over_batch)
    # Over budget (capacity) is rejected during global assembly.
    tasks_outputs = {
        "W1": output("a", 2),
        "W2": output("b", 13),
        "W3": planning_v2.PackageTasksOutput.model_validate(
            {
                "status": "ready", "blockers": [],
                "tasks": [_v2_task("L1", "src/c.py", module="M2", kind="test", criterion="AC-002")],
                "depends_on_packages": [], "handoffs": [],
            }
        ),
    }
    packages_output = planning_v2.PackagesOutput.model_validate(
        {
            "status": "ready", "blockers": [],
            "work_packages": [item.model_dump() for item in all_packages],
            "assignments": [
                {**_assignment("W1", "a", ["AC-001"], deliverables=["src/a_1.py"], write=["src/a_*.py"]), "dependencies": []},
                {**_assignment("W2", "b", [], deliverables=["src/b_1.py"], write=["src/b_*.py"]), "dependencies": []},
                {**_assignment("W3", "c", ["AC-002"], deliverables=["src/c.py"], write=["src/c.py"]), "dependencies": []},
            ],
        }
    )
    graph, meta, errors = planning_v2.assemble_plan(
        packages_output=packages_output, package_outputs=tasks_outputs, spec=spec, design=design,
        acceptance_index=index, extra_sources=set(), capacity_points=15, max_points_per_task=8,
        repository_evidence={"authorized": False},
    )
    assert any("超过容量 15" in error for error in errors)
    graph_ok, _meta, errors_ok = planning_v2.assemble_plan(
        packages_output=packages_output, package_outputs=tasks_outputs, spec=spec, design=design,
        acceptance_index=index, extra_sources=set(), capacity_points=20, max_points_per_task=8,
        repository_evidence={"authorized": False},
    )
    assert errors_ok == []
    assert len(graph_ok.tasks) == 16
    # Legacy helper still enforces its old target (10) while the shared helper
    # supports v2 min_tasks=1 and a separate max_tasks batch limit.
    legacy_batch = PackageTaskBatch(tasks=[TaskCard.model_validate(_v2_task("L1", "src/a.py"))])
    legacy_errors, _ = _prepare_package_tasks(package_a, legacy_batch, 10, spec, design, set())
    assert any("至少需要 10" in error for error in legacy_errors)
    legacy_ok, _ = _prepare_package_tasks(package_a, legacy_batch, 10, spec, design, set(), min_tasks=1)
    assert legacy_ok == []
    legacy_max, _ = _prepare_package_tasks(
        package_a,
        PackageTaskBatch(tasks=[TaskCard.model_validate(_v2_task("L1", "src/a.py")), TaskCard.model_validate(_v2_task("L2", "src/b.py"))]),
        None, spec, design, set(), min_tasks=1, max_tasks=1,
    )
    assert any("单批上限 1" in error for error in legacy_max)


@pytest.mark.asyncio
async def test_truncated_stage_retries_with_blocked_guidance_not_fixed_target(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_tasks:W1"] = [LLMResult(text='{"status":"ready"', finish_reason="length")]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] in {"blocked", "failed"}
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        seen_w1 = [item for item in provider.seen if item["key"] == "planning_v2_tasks:W1"]
        assert len(seen_w1) == 3  # initial + 2 format retries
        feedback = seen_w1[-1]["material"]["validation_feedback"]
        assert any("被截断" in text for text in feedback)
        assert any("blocked" in text and "交付边界" in text for text in feedback)
        assert "target_count" not in seen_w1[0]["material"]
        assert "max_tasks_per_package" in seen_w1[0]["material"]
        assert "available_host_commands" in seen_w1[0]["material"]
        assert "allowed_command_prefixes" in seen_w1[0]["material"]
        assert seen_w1[0]["material"]["shell_metacharacters"]
        package_failure = state["packages"]["W1"]
        assert package_failure["attempts"] == 3
        assert package_failure["retries"] == 2
        assert package_failure["format_retries"] >= 2
        assert package_failure["failed_reason"] == "truncated"
    finally:
        await client.aclose()


def _package_output_from_tasks(tasks, handoffs=None):
    return planning_v2.PackageTasksOutput.model_validate(
        {"status": "ready", "blockers": [], "tasks": tasks, "depends_on_packages": [], "handoffs": handoffs or []}
    )


def test_aggregate_checks_producers_handoffs_write_conflicts_and_unrelated_parallel(tmp_path) -> None:
    spec = SpecDoc.model_validate(SPEC)
    design = DesignDoc.model_validate(DESIGN)
    session = DiscussionSession(
        session_id="S", project_id="P", leader_bot_id="L", participant_bot_ids=["L"],
        status="approved", current_round=1, budget=DiscussionBudget(),
        requirement_snapshot_hash="h", decision_package=DecisionPackage(
            decision_id="D", session_id="S", requirement_snapshot_hash="h",
            proposal_ids=[], dissent_items=[], hard_gate_summary={}, body_md="# req", sha256="d",
        ),
    )
    index = planning_v2.build_acceptance_index(spec, session)
    packages = [
        {"code": "W1", "title": "入口实现", "module": "M1", "summary": "入口", "sources": ["F1"]},
        {"code": "W2", "title": "入口二改", "module": "M1", "summary": "入口", "sources": ["F1"]},
        {"code": "W3", "title": "测试", "module": "M2", "summary": "测试", "sources": ["F1"]},
    ]
    base_assignments = [
        _assignment("W1", "入口", ["AC-001"], collaborators=["W2", "W3"], deliverables=["src/entry.py"], write=["src/entry.py"]),
        _assignment("W2", "入口增强", [], collaborators=["W1"], deliverables=["src/entry.py"], write=["src/entry.py"]),
        _assignment("W3", "测试", [], collaborators=["W1"], deliverables=["tests/test_entry.py"], write=["tests/test_entry.py"]),
    ]
    packages_output = planning_v2.PackagesOutput.model_validate(
        {"status": "ready", "blockers": [], "work_packages": packages, "assignments": base_assignments}
    )
    w1 = _package_output_from_tasks([_v2_task("L1", "src/entry.py")])
    w2 = _package_output_from_tasks([_v2_task("L2", "src/entry.py")])
    w3 = _package_output_from_tasks([_v2_task("L1", "tests/test_entry.py", module="M2", kind="test")])

    # Without explicit serial declaration, two packages modifying the same entry file fail.
    _graph, _meta, errors = planning_v2.assemble_plan(
        packages_output=packages_output,
        package_outputs={"W1": w1, "W2": w2, "W3": w3},
        spec=spec, design=design, acceptance_index=index, extra_sources=set(),
        capacity_points=600, max_points_per_task=8, repository_evidence={"authorized": False},
    )
    assert any("写入冲突" in error for error in errors)

    # Explicit serial dependency allows same-file updates and orders only them;
    # unrelated test task stays parallel to W2.
    serial_assignments = copy.deepcopy(base_assignments)
    serial_assignments[1]["dependencies"] = ["W1"]
    serial_output = planning_v2.PackagesOutput.model_validate(
        {"status": "ready", "blockers": [], "work_packages": packages, "assignments": serial_assignments}
    )
    graph, meta, errors = planning_v2.assemble_plan(
        packages_output=serial_output,
        package_outputs={"W1": w1, "W2": w2, "W3": w3},
        spec=spec, design=design, acceptance_index=index, extra_sources=set(),
        capacity_points=600, max_points_per_task=8, repository_evidence={"authorized": False},
    )
    assert errors == []
    by_code = {task.code: task for task in graph.tasks}
    assert by_code["W1-01"].code in by_code["W2-01"].depends_on
    assert by_code["W3-01"].code not in by_code["W2-01"].depends_on
    assert by_code["W2-01"].code not in by_code["W3-01"].depends_on

    # Missing producer / duplicate producer / delivery path mismatch are reported.
    copy.deepcopy(packages_output.model_dump())
    handoff_consume = {
        "artifact": "src/entry.py", "task_code": "L1", "direction": "consume",
        "other_package": "W1", "evidence": "消费入口文件",
    }
    bad_w3 = _package_output_from_tasks(
        [_v2_task("L1", "tests/test_entry.py", module="M2", kind="test")],
        handoffs=[handoff_consume],
    )
    _graph, _meta, missing_producer = planning_v2.assemble_plan(
        packages_output=packages_output,
        package_outputs={"W1": w1, "W2": w2, "W3": bad_w3},
        spec=spec, design=design, acceptance_index=index, extra_sources=set(),
        capacity_points=600, max_points_per_task=8, repository_evidence={"authorized": False},
    )
    assert any("缺少生产方" in error for error in missing_producer)

    wrong_path_provide = _package_output_from_tasks(
        [_v2_task("L1", "src/other.py")],
        handoffs=[
            {
                "artifact": "src/entry.py", "task_code": "L1", "direction": "provide",
                "other_package": "W2", "evidence": "交付入口",
            }
        ],
    )
    wrong_path_w2 = _package_output_from_tasks(
        [_v2_task("L2", "tests/other.py", kind="test")],
        handoffs=[
            {
                "artifact": "src/entry.py", "task_code": "L2", "direction": "consume",
                "other_package": "W1", "evidence": "消费入口",
            }
        ],
    )
    _graph, _meta, path_errors = planning_v2.assemble_plan(
        packages_output=serial_output,
        package_outputs={"W1": wrong_path_provide, "W2": wrong_path_w2, "W3": w3},
        spec=spec, design=design, acceptance_index=index, extra_sources=set(),
        capacity_points=600, max_points_per_task=8, repository_evidence={"authorized": False},
    )
    assert any("交付路径不符" in error for error in path_errors)


@pytest.mark.asyncio
async def test_invalid_acceptance_reference_triggers_repair_and_manual_flag_is_preserved(tmp_path) -> None:
    spec = copy.deepcopy(SPEC)
    spec["features"][0]["manual"] = [True, False]
    responses = _normal_responses()
    bad_w1 = _task_outputs()["W1"]
    bad_w1 = copy.deepcopy(bad_w1)
    bad_w1["tasks"][0]["acceptance"][0]["cmd"] = [
        "python", "-m", "pytest", "-q", "tests/test_record.py",
    ]
    good_w1 = copy.deepcopy(_task_outputs()["W1"])
    responses["planning_v2_tasks:W1"] = [bad_w1, good_w1]
    responses["planning_v2_repair"] = [
        {
            "base_version": 1,
            "status": "ready",
            "resolutions": [
                {"opinion_id": "SYS-001", "disposition": "拟修复", "rationale": "修正验收引用", "evidence": "程序校验反馈"}
            ],
            "restart_stage": "05",
            "affected_packages": ["W1"],
            "changes": [
                {
                    "object_id": "W1-01",
                    "original_issue": "验收引用了尚未由上游生成的 tests/test_record.py",
                    "change_requirement": "改为验证本任务产出文件并让测试任务负责测试文件",
                    "must_keep": ["AC-001 人工验收标记"],
                }
            ],
            "rechecks": [
                {"opinion_id": "SYS-001", "check": "重新执行全量程序校验", "expected": "验收只引用自身或上游产出文件"}
            ],
            "blockers": [],
        }
    ]
    responses["planning_v2_06_product"] = [_product_review(plan_version=2)]
    responses["planning_v2_07_technical"] = [_technical_review(plan_version=2)]

    # Understanding / strategy need manual verification for the manual criterion.
    understanding = _understanding()
    understanding["coverage"][0]["verification"] = "人工核实保存后页面提示"
    strategy = _strategy()
    strategy["verification"][0]["evidence_kind"] = "人工核实"
    responses["planning_v2_understanding"] = [understanding]
    responses["planning_v2_strategy"] = [strategy]

    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench, spec=spec)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", (state.get("message"), state.get("errors"))
        assert state["current_plan_version"] == 2
        assert state["repair_round"] == 1
        repair_call = next(item for item in provider.seen if item["key"] == "planning_v2_repair")
        assert any("尚未生成" in error or "上游生成" in error for error in repair_call["material"]["program_validation"]["errors"])
        # Manual acceptance criterion remains flagged in the versioned index.
        manual = [row for row in state["acceptance_index"] if row["index"] == "AC-001"][0]
        assert manual["manual"] is True
        assert state["acceptance_index"][1]["manual"] is False
        assert any(task["acceptance"][0]["from_criterion"] == "AC-001；AC-002" for task in run.artifacts["plan"]["tasks"])
        gate = run.gates[-1]
        assert gate["kind"] == "PLAN基线确认" and gate["payload"]["plan_version"] == 2
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_money_unit_mismatch_technical_review_raises_concrete_failure_sample_and_repairs(tmp_path) -> None:
    responses = _normal_responses()
    technical_finding = {
        "id": "T1",
        "severity": "blocking",
        "source": "DESIGN C1 接口单位与消费任务",
        "task_codes": ["W1-01", "W3-01"],
        "failure_condition": "生产方按分返回 amount_cents=100，消费方按元展示 100 元，用户看到 10000 倍金额",
        "impact": "金额显示错误",
        "minimal_fix": "统一 C1 金额单位为分并在 W3 按分转元显示",
        "recheck": "以 100 分输入断言页面显示 1.00 元",
    }
    technical_v2_ok = _technical_review(
        plan_version=2,
        findings=[],
    )
    responses["planning_v2_06_product"] = [_product_review(plan_version=1), _product_review(plan_version=2)]
    responses["planning_v2_07_technical"] = [
        {
            **_technical_review(plan_version=1, verdict="revise", findings=[technical_finding]),
            "coverage": [
                _technical_coverage(
                    "关键依赖",
                    "C1 金额接口的提供方与消费方",
                    "DESIGN C1 同时约束 W1-01 提供方与 W3-01 消费方",
                    "通过",
                    ["W1-01", "W3-01"],
                ),
                _technical_coverage(
                    "共享资源",
                    "W1-01 与 W3-01 的写入范围",
                    "两个任务写入不同文件，无并行写冲突",
                    "通过",
                    ["W1-01", "W3-01"],
                ),
                _technical_coverage(
                    "接口一致性",
                    "C1 amount_cents 金额单位",
                    "W1-01 按分返回 amount_cents=100，W3-01 却按元显示为 100 元，偏差 100 倍",
                    "不通过",
                    ["W1-01", "W3-01"],
                ),
                _technical_coverage(
                    "验收可执行性",
                    "W2-01 金额验收测试",
                    "现有测试未以 100 分输入断言页面显示 1.00 元",
                    "通过",
                    ["W2-01"],
                ),
                _technical_coverage(
                    "集成与交付路径",
                    "W1-01 输出至 W3-01 页面展示",
                    "交付路径存在，但金额单位未在两端统一",
                    "通过",
                    ["W1-01", "W3-01"],
                ),
            ],
        },
        technical_v2_ok,
    ]
    repaired_w3 = copy.deepcopy(_task_outputs()["W3"])
    repaired_w3["tasks"][0]["description"] = "页面按分读取 C1 并转换为元显示，验证 100 分显示 1.00 元"
    responses["planning_v2_tasks:W3"] = [copy.deepcopy(_task_outputs()["W3"]), repaired_w3]
    responses["planning_v2_repair"] = [
        {
            "base_version": 1,
            "status": "ready",
            "resolutions": [
                {"opinion_id": "TR-001", "disposition": "拟修复", "rationale": "统一金额单位", "evidence": "DESIGN C1"}
            ],
            "restart_stage": "05",
            "affected_packages": ["W3"],
            "changes": [
                {
                    "object_id": "W3-01",
                    "original_issue": "消费方按元展示而提供方返回分",
                    "change_requirement": "按 C1 约定使用分并在页面转换为元显示",
                    "must_keep": ["C1 提供方单位不变"],
                }
            ],
            "rechecks": [
                {"opinion_id": "TR-001", "check": "以 100 分输入断言页面 1.00 元", "expected": "通过"}
            ],
            "blockers": [],
        }
    ]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", (state.get("message"), state.get("errors"))
        assert state["current_plan_version"] == 2
        repair_call = next(item for item in provider.seen if item["key"] == "planning_v2_repair")
        assert "100 分" in json.dumps(repair_call["material"]["technical_review"], ensure_ascii=False)
        assert "amount_cents" in json.dumps(repair_call["material"]["technical_review"], ensure_ascii=False)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_blocked_stage_keeps_partial_valid_data_and_stops_downstream(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_strategy"] = [
        {
            "status": "blocked",
            "baseline": {
                "project_state": "未知",
                "items": [],
                "notes": "仓库未授权，无法确认入口",
            },
            "first_journey": {"start": "", "real_steps": [], "observable_end": "", "verification": ""},
            "contracts": [],
            "shared_resources": [],
            "dependencies": [],
            "risks": [],
            "verification": [],
            "blockers": [
                {
                    "code": "B1",
                    "evidence": ["需要入口文件以确认路由注册归属"],
                    "impact": "无法确定共享入口写入归属",
                    "needed": "请提供入口文件或授权只读证据",
                    "owner": "项目负责人",
                }
            ],
        }
    ]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "blocked"
        assert state["blocked_stage"] == "03"
        assert state["stages"]["03"]["status"] == "blocked"
        assert state["stages"]["03"]["output"]["baseline"]["notes"] == "仓库未授权，无法确认入口"
        assert state["blockers"][0]["code"] == "B1"
        assert not any(item["key"] == "planning_v2_packages" for item in provider.seen)
        assert "04" not in state["stages"]
        gate = run.gates[-1]
        assert gate["kind"] == "文档检查失败"
        assert gate["payload"]["blockers"][0]["needed"] == "请提供入口文件或授权只读证据"
        assert "plan" not in run.artifacts
        assert not any(item["kind"] == "PLAN基线确认" for item in run.gates)
    finally:
        await client.aclose()


def test_mixed_planning_version_is_rejected_and_duplicate_producer_is_detected() -> None:
    spec = SpecDoc.model_validate(SPEC)
    design = DesignDoc.model_validate(DESIGN)
    session = DiscussionSession(
        session_id="S", project_id="P", leader_bot_id="L", participant_bot_ids=["L"],
        status="approved", current_round=1, budget=DiscussionBudget(),
        requirement_snapshot_hash="h", decision_package=DecisionPackage(
            decision_id="D", session_id="S", requirement_snapshot_hash="h",
            proposal_ids=[], dissent_items=[], hard_gate_summary={}, body_md="# req", sha256="d",
        ),
        planning_version=2,
    )
    run = RunState(id="R", project_id="P", idea="x")
    run.artifacts["planning_version"] = 1
    with pytest.raises(Exception, match="不一致|混用"):
        planning_v2.effective_planning_version(session, run)
    index = planning_v2.build_acceptance_index(spec, session)
    packages = [
        {"code": "W1", "title": "一", "module": "M1", "summary": "a", "sources": ["F1"]},
        {"code": "W2", "title": "二", "module": "M1", "summary": "b", "sources": ["F1"]},
        {"code": "W3", "title": "三", "module": "M2", "summary": "c", "sources": ["F1"]},
    ]
    assignments = [
        _assignment("W1", "a", ["AC-001"], collaborators=["W2"], deliverables=["src/a.py"], write=["src/a.py"]),
        _assignment("W2", "b", [], collaborators=["W1"], deliverables=["src/b.py"], write=["src/b.py"]),
        _assignment("W3", "c", ["AC-002"], collaborators=[], deliverables=["tests/c.py"], write=["tests/c.py"]),
    ]
    packages_output = planning_v2.PackagesOutput.model_validate(
        {"status": "ready", "blockers": [], "work_packages": packages, "assignments": assignments}
    )
    # Duplicate producer across packages is reported.
    w1_dup = _package_output_from_tasks([_v2_task("L1", "src/a.py")], handoffs=[
        {"artifact": "shared-api", "task_code": "L1", "direction": "provide", "other_package": "W2", "evidence": "提供 A"}
    ])
    w1_dup.handoffs = [
        w1_dup.handoffs[0],
        w1_dup.handoffs[0].model_copy(update={"task_code": "L1"}),
    ]
    w2_dup = _package_output_from_tasks([_v2_task("L1", "src/b.py")], handoffs=[
        {"artifact": "shared-api", "task_code": "L1", "direction": "provide", "other_package": "W1", "evidence": "重复提供"},
    ])
    w3 = _package_output_from_tasks([_v2_task("L1", "tests/c.py", module="M2", kind="test")])
    _graph, _meta, errors = planning_v2.assemble_plan(
        packages_output=packages_output,
        package_outputs={"W1": w1_dup, "W2": w2_dup, "W3": w3},
        spec=spec, design=design, acceptance_index=index, extra_sources=set(),
        capacity_points=600, max_points_per_task=8, repository_evidence={"authorized": False},
    )
    assert any("重复生产方" in error for error in errors)


def test_repair_validator_requires_every_conflicting_finding_resolution() -> None:
    reviews = {
        "product": {"output": {"plan_version": 1, "verdict": "revise", "findings": [{"id": "1", "source": "需求", "task_location": "W1-01", "counterexample": "x", "impact": "y", "minimal_fix": "z", "recheck": "r"}]}},
        "technical": {"output": {"plan_version": 1, "verdict": "revise", "findings": [{"id": "1", "source": "任务", "task_codes": ["W1-01"], "failure_condition": "x", "impact": "y", "minimal_fix": "z", "recheck": "r"}]}},
    }
    missing_one = planning_v2.RepairOutput.model_validate(
        {
            "base_version": 1,
            "status": "ready",
            "resolutions": [{"opinion_id": "PR-001", "disposition": "拟修复", "rationale": "fix"}],
            "restart_stage": "05",
            "affected_packages": ["W1"],
            "changes": [{"object_id": "W1-01", "original_issue": "x", "change_requirement": "y"}],
            "rechecks": [{"check": "z"}],
            "blockers": [],
        }
    )
    errors = planning_v2.validate_repair(
        missing_one, plan_version=1, reviews=reviews,
        package_codes=["W1"], task_codes=["W1-01"], acceptance_index=[],
    )
    assert any("遗漏评审意见" in error and "TR-001" in error for error in errors)
    assert not any("编号重复" in error for error in errors)


def test_targeted_repair_packages_propagates_dependencies_interfaces_and_shared_resources() -> None:
    def packages_for(modules: dict[str, str], deps: dict[str, list[str]] | None = None):
        deps = deps or {}
        wps = [
            {"code": code, "title": f"工作包 {code}", "module": module, "summary": "负责模块", "sources": ["F1"]}
            for code, module in modules.items()
        ]
        assignments = [
            {
                "package_code": code,
                "scope": "实现范围",
                "deliverables": [f"src/{code}.py"],
                "dependencies": list(deps.get(code) or []),
                "write_ownership": [f"src/{code}.py"],
                "completion_criteria": ["实现并通过验收"],
                "complexity": "小",
                "complexity_reason": "单模块改动",
                "implementation_owner": "coder",
                "verification_owner": "tester",
                "integration_owner": "leader",
            }
            for code in modules
        ]
        return planning_v2.PackagesOutput.model_validate(
            {"status": "ready", "blockers": [], "work_packages": wps, "assignments": assignments}
        )

    def repair(package: str, text: str):
        return planning_v2.RepairOutput.model_validate(
            {
                "base_version": 1,
                "status": "ready",
                "resolutions": [],
                "restart_stage": "05",
                "affected_packages": [package],
                "changes": [
                    {"object_id": f"{package}-01", "original_issue": "问题", "change_requirement": text}
                ],
                "rechecks": [{"check": "重新校验", "expected": "通过"}],
                "blockers": [],
            }
        )

    base_strategy = copy.deepcopy(_strategy())
    base_strategy["contracts"] = []
    base_strategy["dependencies"] = []
    base_strategy["shared_resources"] = []

    packages = packages_for({"W1": "M1", "W2": "M2", "W3": "M3"})
    strategy = planning_v2.StrategyOutput.model_validate(base_strategy)
    assert planning_v2._targeted_repair_packages(repair("W2", "修正测试断言"), packages, strategy, restart_stage="05") == {"W2"}

    dependent_packages = packages_for({"W1": "M1", "W2": "M2", "W3": "M3"}, {"W2": ["W1"], "W3": ["W1"]})
    assert planning_v2._targeted_repair_packages(repair("W1", "修复存储实现"), dependent_packages, strategy, restart_stage="05") == {"W1", "W2", "W3"}

    interface_strategy = copy.deepcopy(base_strategy)
    interface_strategy["contracts"] = [
        {
            "interface_code": "C1",
            "provider_module": "M1",
            "consumer_modules": ["M3"],
            "inputs": ["record"],
            "outputs": ["record"],
            "error_semantics": "失败返回错误",
            "integration_evidence": "W3 调用 M1",
            "start_condition": "约定已确定即可开工",
        }
    ]
    assert planning_v2._targeted_repair_packages(
        repair("W1", "调整 C1 接口契约并同步消费方"),
        packages,
        planning_v2.StrategyOutput.model_validate(interface_strategy),
        restart_stage="05",
    ) == {"W1", "W3"}

    resource_strategy = copy.deepcopy(base_strategy)
    resource_strategy["shared_resources"] = [
        {
            "resource": "shared_table",
            "owner_module": "M1",
            "access": "读写",
            "merge_owner": "M1",
            "serial_constraints": ["M2"],
        }
    ]
    assert planning_v2._targeted_repair_packages(
        repair("W1", "调整共享资源 shared_table 写入约束"),
        packages,
        planning_v2.StrategyOutput.model_validate(resource_strategy),
        restart_stage="05",
    ) == {"W1", "W2"}


def test_program_validation_findings_have_stable_system_ids_and_are_resolved() -> None:
    reviews = {
        "product": {"output": {"findings": [{"id": "7"}]}},
        "technical": {"output": {"findings": [{"id": "7"}]}},
    }
    rows = planning_v2._all_review_finding_ids(reviews, ["验收命令引用了尚未生成的文件测试"])
    assert set(rows) == {"PR-001", "TR-001", "SYS-001"}
    resolved = planning_v2.RepairOutput.model_validate(
        {
            "base_version": 1,
            "status": "ready",
            "resolutions": [
                {"opinion_id": "PR-001", "disposition": "拟修复", "rationale": "fix"},
                {"opinion_id": "TR-001", "disposition": "拟修复", "rationale": "fix"},
                {"opinion_id": "SYS-001", "disposition": "拟修复", "rationale": "fix"},
            ],
            "restart_stage": "05",
            "affected_packages": ["W1"],
            "changes": [{"object_id": "W1-01", "original_issue": "x", "change_requirement": "y"}],
            "rechecks": [{"check": "z"}],
            "blockers": [],
        }
    )
    errors = planning_v2.validate_repair(
        resolved, plan_version=1, reviews=reviews,
        package_codes=["W1"], task_codes=["W1-01"], acceptance_index=[],
        program_errors=["验收命令引用了尚未生成的文件测试"],
    )
    assert not any("编号重复" in error or "遗漏评审意见" in error for error in errors), errors


@pytest.mark.asyncio
async def test_new_session_defaults_to_v2_and_allows_explicit_legacy_version(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, {})
    from httpx import ASGITransport, AsyncClient

    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
        project_id = bench.create_project("P1")["id"]
        leader = (await client.post("/api/bots", json=_bot_body("Leader", "leader"))).json()["bot_id"]
        pm = (await client.post("/api/bots", json=_bot_body("PM", "pm"))).json()["bot_id"]
        backend = (await client.post("/api/bots", json=_bot_body("Backend", "backend"))).json()["bot_id"]
        for bot_id, is_leader in ((leader, True), (pm, False), (backend, False)):
            await client.post(
                f"/api/projects/{project_id}/memberships",
                json={"bot_id": bot_id, "role_in_project": "dev", "is_leader": is_leader},
            )
        base = {
            "leader_bot_id": leader,
            "participant_bot_ids": [leader, pm, backend],
            "requirement_snapshot": "保存并重新打开查看",
        }
        created = await client.post(
            f"/api/projects/{project_id}/discussion-sessions",
            json=base,
            headers={"X-Bot-Id": leader},
        )
        assert created.status_code == 201, created.text
        assert created.json()["planning_version"] == 2
        legacy = await client.post(
            f"/api/projects/{project_id}/discussion-sessions",
            json={**base, "planning_version": 1},
            headers={"X-Bot-Id": leader},
        )
        assert legacy.status_code == 201, legacy.text
        assert legacy.json()["planning_version"] == 1
        invalid = await client.post(
            f"/api/projects/{project_id}/discussion-sessions",
            json={**base, "planning_version": 9},
            headers={"X-Bot-Id": leader},
        )
        assert invalid.status_code == 400


@pytest.mark.asyncio
async def test_escalate_takes_priority_over_revise_and_never_calls_repair(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_06_product"] = [
        _product_review(
            verdict="revise",
            findings=[
                {
                    "id": "P1", "severity": "major", "source": "批准需求", "task_location": "W2-01",
                    "counterexample": "缺断言", "impact": "验收遗漏", "minimal_fix": "补断言", "recheck": "重跑",
                }
            ],
            coverage=[
                _product_coverage("AC-001"),
                _product_coverage(
                    "AC-002",
                    status="缺失",
                    basis="W2-01 没有断言重新打开读取已保存内容",
                    expected="重新打开页面后验证仍展示已保存内容",
                ),
            ],
        )
    ]
    responses["planning_v2_07_technical"] = [
        {
            **_technical_review(plan_version=1, verdict="escalate", findings=[
                {
                    "id": "T1", "severity": "blocking", "source": "DESIGN 未规定金额单位", "task_codes": ["W1-01"],
                    "failure_condition": "设计未规定单位且存在多种对外解释", "impact": "金额可能错 100 倍",
                    "minimal_fix": "请负责人裁决单位", "recheck": "统一单位后重跑金额用例",
                }
            ]),
            "coverage": [
                _technical_coverage(
                    "关键依赖",
                    "W1-01 至 W3-01 的金额接口依赖",
                    "DESIGN C1 未规定金额单位，跨任务依赖无法确定一致契约",
                    "无法判断",
                    ["W1-01", "W3-01"],
                ),
                _technical_coverage(
                    "共享资源",
                    "W1-01/W2-01/W3-01 并行写入资源",
                    "任务链为串行包依赖，不涉及并行共享写资源",
                    "无法判断",
                    [],
                    applicable=False,
                    reason="当前工作包通过依赖串行执行，不存在并行共享写资源冲突",
                ),
                _technical_coverage(
                    "接口一致性",
                    "C1 金额单位定义",
                    "DESIGN 未给出单位，存在按元或按分两种解释",
                    "无法判断",
                    ["W1-01", "W3-01"],
                ),
                _technical_coverage(
                    "验收可执行性",
                    "W2-01 金额断言",
                    "缺少统一单位，验收 Expected 值无法确定",
                    "无法判断",
                    ["W2-01"],
                ),
                _technical_coverage(
                    "交付路径",
                    "W1-01 输出到 W3-01 页面展示",
                    "交付路径存在，但金额单位未裁决导致集成结论待定",
                    "无法判断",
                    ["W1-01", "W3-01"],
                ),
            ],
        }
    ]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "needs_human"
        assert not any(item["key"] == "planning_v2_repair" for item in provider.seen)
        assert state["user_decisions"][0]["finding_id"] == "TR-001"
        assert state["current_plan_version"] == 1
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        assert run.tasks == {}
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_missing_reviewer_role_is_an_explicit_error_and_never_simulated_pass(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, _normal_responses())
    client, session, run = await _seed_planning_v2(app, bench, with_reviewers=False)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts.get("planning_v2") or {}
        assert state.get("status") != "passed"
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        gate = run.gates[-1]
        assert gate["kind"] == "文档检查失败"
        assert gate["payload"]["retry"] == "plan"
        assert any("缺少产品评审角色" in error or "缺少评审角色" in error for error in gate["payload"]["errors"])
        assert provider.seen == []
        assert run.tasks == {}
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_reviewer_contexts_do_not_receive_leader_private_memory_or_each_other(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, _normal_responses())
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        from app.bots.registry import BotRegistry
        from app.memory.store import MemoryStore
        from app.schemas.memory import MemoryCreate

        async with bench.db_session() as db:
            bots = await BotRegistry(db).list_all()
            by_role = {bot.role_template: bot.bot_id for bot in bots}
            for owner, marker in (
                (session.leader_bot_id, "LEADER-PRIVATE-MEMORY-ONLY"),
                (by_role["pm"], "PRODUCT-PRIVATE-MEMORY-ONLY"),
                (by_role["backend"], "TECHNICAL-PRIVATE-MEMORY-ONLY"),
            ):
                await MemoryStore(db).create(
                    MemoryCreate(
                        owner_bot_id=owner,
                        visibility="private",
                        sources=[],
                        body={"text": marker},
                        title=marker,
                    )
                )
            await db.commit()
        await planning.prepare_run(bench, session)
        assert run.artifacts["planning_v2"]["status"] == "passed"
        product_call = next(item for item in provider.seen if item["key"] == "planning_v2_06_product")
        technical_call = next(item for item in provider.seen if item["key"] == "planning_v2_07_technical")
        leader_call = next(item for item in provider.seen if item["key"] == "planning_v2_understanding")
        assert "PRODUCT-PRIVATE-MEMORY-ONLY" in product_call["system"]
        assert "LEADER-PRIVATE-MEMORY-ONLY" not in product_call["system"]
        assert "TECHNICAL-PRIVATE-MEMORY-ONLY" not in product_call["system"]
        assert "TECHNICAL-PRIVATE-MEMORY-ONLY" in technical_call["system"]
        assert "LEADER-PRIVATE-MEMORY-ONLY" not in technical_call["system"]
        assert "PRODUCT-PRIVATE-MEMORY-ONLY" not in technical_call["system"]
        assert "LEADER-PRIVATE-MEMORY-ONLY" in leader_call["system"]
        assert "LEADER-PRIVATE-MEMORY-ONLY" not in json.dumps(product_call["material"], ensure_ascii=False)
        assert "LEADER-PRIVATE-MEMORY-ONLY" not in json.dumps(technical_call["material"], ensure_ascii=False)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_review_timeout_does_not_pass_and_retry_reuses_completed_review(tmp_path) -> None:
    holder = {"fail": True}

    def product(provider, material):
        if holder["fail"]:
            return TimeoutError("review timeout")
        return _product_review(plan_version=material.get("plan_version", 1))

    responses = _normal_responses()
    responses["planning_v2_06_product"] = [product]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "blocked"
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        assert state["reviews"]["product"]["status"] == "failed"
        assert state["reviews"]["technical"]["status"] == "completed"
        assert run.tasks == {}
        failure_gate = next(
            gate for gate in reversed(run.gates) if gate["kind"] == "文档检查失败"
        )
        technical_seen_before = sum(1 for item in provider.seen if item["key"] == "planning_v2_07_technical")
        assert technical_seen_before == 1
        holder["fail"] = False
        await bench.resolve_gate(run, failure_gate["id"], "approve", {})
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", (state.get("message"), state.get("errors"))
        assert state["current_plan_version"] == 1  # retry did not create a new plan version
        technical_seen_after = sum(1 for item in provider.seen if item["key"] == "planning_v2_07_technical")
        assert technical_seen_after == 1  # completed technical review reused
        gate = run.gates[-1]
        assert gate["kind"] == "PLAN基线确认" and gate["payload"]["plan_version"] == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_review_versions_must_match_current_plan_and_old_reply_is_rejected(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_07_technical"] = [_technical_review(plan_version=2)]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "blocked"
        assert state["reviews"]["combined"]["verdict"] == "incomplete"
        assert state["reviews"]["technical"]["status"] == "failed"
        assert any("版本" in error for error in state["reviews"]["technical"].get("errors") or [])
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        technical_calls = [item for item in provider.seen if item["key"] == "planning_v2_07_technical"]
        assert len(technical_calls) == 3  # 2 bounded validation retries + initial attempt
        assert run.tasks == {}
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_two_repair_rounds_then_failure_requires_human_without_plan_gate(tmp_path) -> None:
    def product(provider, material):
        return _product_review(
            plan_version=material.get("plan_version", 1),
            verdict="revise",
            findings=[
                {
                    "id": "P1",
                    "severity": "blocking",
                    "source": "批准需求 F1 第二条验收",
                    "task_location": "W2-01",
                    "counterexample": "重新打开读取仍未验证",
                    "impact": "第二条验收可能失败",
                    "minimal_fix": "增加重新读取断言",
                    "recheck": "重跑测试",
                }
            ],
            coverage=[
                _product_coverage("AC-001"),
                _product_coverage(
                    "AC-002",
                    status="缺失",
                    basis="重新打开读取断言仍未验证，无法观察已保存内容",
                    expected="重新打开后断言读到刚才保存的内容",
                ),
            ],
        )

    def technical(provider, material):
        return _technical_review(plan_version=material.get("plan_version", 1))

    def repair(provider, material):
        return {
            "base_version": material.get("base_version", material.get("plan_version", 1)),
            "status": "ready",
            "resolutions": [
                {"opinion_id": "PR-001", "disposition": "拟修复", "rationale": "补充断言", "evidence": ""}
            ],
            "restart_stage": "05",
            "affected_packages": ["W2"],
            "changes": [
                {
                    "object_id": "W2-01",
                    "original_issue": "缺少重读断言",
                    "change_requirement": "补充重读断言",
                    "must_keep": ["AC-001"],
                }
            ],
            "rechecks": [{"opinion_id": "PR-001", "check": "重读测试", "expected": "通过"}],
            "blockers": [],
        }

    responses = _normal_responses()
    responses["planning_v2_06_product"] = [product]
    responses["planning_v2_07_technical"] = [technical]
    responses["planning_v2_repair"] = [repair]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "needs_human"
        assert state["repair_round"] == 2
        assert state["current_plan_version"] == 3
        assert len([item for item in provider.seen if item["key"] == "planning_v2_repair"]) == 2
        assert state["user_decisions"]
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        assert run.tasks == {}
        assert project_workflow_projection(run=run).stage == "blocked"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_v2_local_rework_and_baseline_reapproval_bind_distinct_plan_approvals(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, _normal_responses())
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        initial_gate = run.gates[-1]
        assert initial_gate["kind"] == "PLAN基线确认"
        first = await bench.resolve_gate(
            run, initial_gate["id"], "approve", {}, actor="owner", expected_revision=run.revision
        )
        assert first["status"] == "executing"
        assert run.artifacts.get("plan_approval_version") == 1
        assert initial_gate["payload"].get("approval_category") == "initial_development_plan"

        # Local rework approval: only PLAN changes and must bind to the approved base plan.
        local_plan = copy.deepcopy(run.artifacts["plan"])
        local_plan["tasks"][0]["description"] = "局部返修后的任务说明"
        local_candidate = bench._create_candidate(
            run,
            {"plan": local_plan},
            ["PLAN"],
            source_kind="rework",
            mode="dependency_repair",
            affected={"W1-01"},
        )
        local_gate = next(
            gate
            for gate in reversed(run.gates)
            if (gate.get("payload") or {}).get("candidate_id") == local_candidate["candidate_id"]
        )
        local_binding = local_candidate["approval_binding"]
        assert local_binding["approval_category"] == "local_rework_plan"
        assert local_binding["planning_version"] == 2
        assert local_binding["base_plan_version"] == 1
        assert local_binding["candidate_plan_version"] == 2
        assert local_binding["base_plan_hash"]
        assert local_gate["payload"]["approval_category"] == "local_rework_plan"
        assert local_gate["payload"]["planning_version"] == 2
        assert local_gate["payload"]["base_plan_version"] == 1
        assert local_gate["payload"]["plan_version"] == 2
        assert local_gate["payload"]["base_plan_hash"] == local_binding["base_plan_hash"]

        original_payload = copy.deepcopy(local_gate["payload"])
        local_gate["payload"]["approval_category"] = "baseline_reapproval"
        with pytest.raises(Exception, match="审批|绑定|类别"):
            await bench.resolve_gate(
                run,
                local_gate["id"],
                "approve",
                {},
                actor="owner",
                expected_revision=run.revision,
            )
        assert local_gate["status"] == "pending"
        local_gate["payload"] = original_payload

        adopted = await bench.resolve_gate(
            run,
            local_gate["id"],
            "approve",
            {},
            actor="owner",
            expected_revision=run.revision,
        )
        assert adopted["status"] == "adopted"
        assert run.artifacts["plan"]["tasks"][0]["description"] == "局部返修后的任务说明"
        assert run.artifacts.get("plan_approval_version") == 2

        # Baseline reapproval: DESIGN/PLAN baseline changes require the separate category.
        changed_design = copy.deepcopy(run.artifacts["design"])
        changed_design["baseline_change_note"] = "设计基线变更"
        baseline_candidate = bench._create_candidate(
            run,
            {"design": changed_design, "plan": copy.deepcopy(run.artifacts["plan"])},
            ["DESIGN", "PLAN"],
            source_kind="cr",
            mode="cr",
        )
        baseline_gate = next(
            gate
            for gate in reversed(run.gates)
            if (gate.get("payload") or {}).get("candidate_id") == baseline_candidate["candidate_id"]
        )
        baseline_binding = baseline_candidate["approval_binding"]
        assert baseline_binding["approval_category"] == "baseline_reapproval"
        assert baseline_binding["base_plan_version"] == 2
        assert baseline_binding["candidate_plan_version"] == 3
        assert baseline_gate["payload"]["approval_category"] == "baseline_reapproval"
        assert baseline_gate["payload"]["plan_version"] == 3

        adopted_baseline = await bench.resolve_gate(
            run,
            baseline_gate["id"],
            "approve",
            {},
            actor="owner",
            expected_revision=run.revision,
        )
        assert adopted_baseline["status"] == "adopted"
        assert run.artifacts["design"]["baseline_change_note"] == "设计基线变更"
        assert run.artifacts.get("plan_approval_version") == 3
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_old_review_cannot_be_approved_and_duplicate_confirm_creates_tasks_once(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, _normal_responses())
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        gate = run.gates[-1]
        assert gate["kind"] == "PLAN基线确认"
        saved_version = run.artifacts["planning_v2"]["reviews"]["technical"]["output"]["plan_version"]
        run.artifacts["planning_v2"]["reviews"]["technical"]["output"]["plan_version"] = 0
        with pytest.raises(Exception, match="旧计划版本|双评审|计划"):
            await bench.resolve_gate(run, gate["id"], "approve", {})
        assert gate["status"] == "pending"
        assert run.tasks == {}
        run.artifacts["planning_v2"]["reviews"]["technical"]["output"]["plan_version"] = saved_version
        first = await bench.resolve_gate(run, gate["id"], "approve", {})
        assert first["status"] == "executing"
        tasks_snapshot = copy.deepcopy(run.tasks)
        assert len(tasks_snapshot) == 3
        with pytest.raises(Exception):
            await bench.resolve_gate(run, gate["id"], "approve", {})
        assert set(run.tasks) == set(tasks_snapshot)
        assert len(run.tasks) == 3
        # Concurrent duplicate click: only one resolution mutates state.
        run2_app, bench2, _provider2 = _app(tmp_path / "dup", _normal_responses())
        client2, session2, run2 = await _seed_planning_v2(run2_app, bench2)
        await planning.prepare_run(bench2, session2)
        gate2 = run2.gates[-1]
        results = await asyncio.gather(
            bench2.resolve_gate(run2, gate2["id"], "approve", {}),
            bench2.resolve_gate(run2, gate2["id"], "approve", {}),
            return_exceptions=True,
        )
        successes = [item for item in results if isinstance(item, dict)]
        assert len(successes) == 1
        assert len(run2.tasks) == 3
        await client2.aclose()
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_freeze_conflict_offers_choices_and_replans_current_config_preserving_history(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_06_product"] = [
        lambda provider, material: _product_review(plan_version=material.get("plan_version", 1))
    ]
    responses["planning_v2_07_technical"] = [
        lambda provider, material: _technical_review(plan_version=material.get("plan_version", 1))
    ]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed"
        gate = run.gates[-1]
        original_capacity = int(run.limits["plan"]["capacity_points"])
        old_digest = state["manifest_digest"]
        calls_before_conflict = len(provider.seen)
        run.limits["plan"]["capacity_points"] = original_capacity + 1
        with pytest.raises(Exception) as excinfo:
            await bench.resolve_gate(
                run, gate["id"], "approve", {}, actor="owner", expected_revision=run.revision
            )
        assert "冻结输入已变化" in str(excinfo.value)
        assert "策略限制" in str(excinfo.value)
        state = run.artifacts["planning_v2"]
        conflict = state.get("freeze_conflict") or {}
        assert conflict.get("active") is True
        assert [choice["action"] for choice in conflict["choices"]] == [
            "restore_environment",
            "replan_current_config",
            "pause_project",
        ]
        assert "policy_limits" in conflict["changed_fields"]
        assert any("策略限制" in section for section in conflict["changed_sections"])
        assert gate["status"] == "pending"
        assert gate["payload"]["freeze_conflict"]["active"] is True
        assert len(provider.seen) == calls_before_conflict

        result = await bench.resolve_gate(
            run,
            gate["id"],
            "approve",
            {"freeze_action": "replan_current_config"},
            actor="owner",
            expected_revision=run.revision,
        )
        assert (result.get("gate") or result).get("kind") == "PLAN基线确认", result
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", (state.get("message"), state.get("errors"))
        assert state["planning_round"] == 2
        assert state["current_plan_version"] == 2
        assert state["final_plan_version"] == 2
        assert state["manifest_digest"] != old_digest
        assert int(state["manifest"]["policy_limits"]["capacity_points"]) == original_capacity + 1
        assert not (state.get("freeze_conflict") or {})
        assert state["reviews"]["product"]["plan_version"] == 2
        assert state["reviews"]["technical"]["plan_version"] == 2
        old_version = state["versions"]["1"]
        assert old_version["reviews"]["product"]["plan_version"] == 1
        assert old_version.get("invalidated_reviews") is True
        assert old_version.get("storage_path")
        events = [item for item in state["history"] if item.get("event") == "replan_current_config"]
        assert events
        assert events[-1]["from_version"] == 1
        assert events[-1]["to_version"] == 2
        assert events[-1]["from_round"] == 1
        assert events[-1]["to_round"] == 2
        assert events[-1]["old_manifest_digest"] != events[-1]["new_manifest_digest"]
        assert events[-1]["invalidated_reviews"] is True
        assert gate["status"] != "pending"
        pending_plan = [
            item
            for item in run.gates
            if item.get("kind") == "PLAN基线确认" and item.get("status") == "pending"
        ]
        assert len(pending_plan) == 1
        assert pending_plan[0]["payload"]["plan_version"] == 2
        assert pending_plan[0]["payload"]["manifest_digest"] == state["manifest_digest"]
        assert run.tasks == {}
        assert len(provider.seen) > calls_before_conflict
        reviewed_versions = [
            item["material"].get("plan_version")
            for item in provider.seen
            if item["operation"] == "planning_v2_06_product"
        ]
        assert 1 in reviewed_versions and 2 in reviewed_versions

        await bench.resolve_gate(
            run,
            pending_plan[0]["id"],
            "approve",
            {},
            actor="owner",
            expected_revision=run.revision,
        )
        assert len(run.tasks) == 3
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_freeze_conflict_pause_stops_and_restore_environment_resumes(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, _normal_responses())
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        gate = run.gates[-1]
        original_capacity = int(run.limits["plan"]["capacity_points"])
        run.limits["plan"]["capacity_points"] = original_capacity + 1
        with pytest.raises(Exception):
            await bench.resolve_gate(
                run, gate["id"], "approve", {}, actor="owner", expected_revision=run.revision
            )
        calls_before = len(provider.seen)
        paused = await bench.resolve_gate(
            run,
            gate["id"],
            "approve",
            {"freeze_action": "pause_project"},
            actor="owner",
            expected_revision=run.revision,
        )
        assert paused.get("status") == "paused"
        assert run.paused is True
        assert gate["status"] == "pending"
        assert (run.artifacts["planning_v2"].get("freeze_conflict") or {}).get("active") is True
        assert len(provider.seen) == calls_before

        with pytest.raises(Exception) as excinfo:
            await bench.resolve_gate(
                run,
                gate["id"],
                "approve",
                {"freeze_action": "restore_environment"},
                actor="owner",
                expected_revision=run.revision,
            )
        assert "恢复" in str(excinfo.value) or "冻结输入" in str(excinfo.value)
        assert gate["status"] == "pending"
        assert len(provider.seen) == calls_before

        run.limits["plan"]["capacity_points"] = original_capacity
        result = await bench.resolve_gate(
            run,
            gate["id"],
            "approve",
            {"freeze_action": "restore_environment"},
            actor="owner",
            expected_revision=run.revision,
        )
        assert result.get("status") == "executing"
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed"
        assert not (state.get("freeze_conflict") or {})
        assert gate["status"] == "approved"
        assert run.paused is False
        assert len(run.tasks) == 3
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_gate_rejects_when_policy_limits_or_manifest_change(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, _normal_responses())
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        gate = run.gates[-1]
        original = run.limits["plan"]["capacity_points"]
        run.limits["plan"]["capacity_points"] = original + 1
        with pytest.raises(Exception, match="策略限制"):
            await bench.resolve_gate(run, gate["id"], "approve", {})
        assert gate["status"] == "pending" and run.tasks == {}
        run.limits["plan"]["capacity_points"] = original
        # Role version changes must also fail closed at approval time.
        from app.bots.registry import BotRegistry
        from app.schemas.bot import BotPatch

        async with bench.db_session() as db:
            await BotRegistry(db).update(
                session.leader_bot_id, BotPatch(display_name="Leader changed")
            )
            await db.commit()
        with pytest.raises(Exception, match="冻结输入已变化"):
            await bench.resolve_gate(run, gate["id"], "approve", {})
        async with bench.db_session() as db:
            await BotRegistry(db).update(
                session.leader_bot_id, BotPatch(display_name="Leader")
            )
            await db.commit()
        assert gate["status"] == "pending" and run.tasks == {}
        # Resume with a mismatched frozen manifest must fail closed, not downgrade.
        run.limits["plan"]["capacity_points"] = original + 1
        result = await planning_v2.run_planning_v2(
            bench,
            run,
            session,
            spec=SpecDoc.model_validate(run.artifacts["spec"]),
            design=DesignDoc.model_validate(run.artifacts["design"]),
        )
        assert result["status"] == "blocked"
        assert any("冻结" in error or "恢复" in error for error in result["errors"])
        assert run.tasks == {}
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_restart_mid_planning_preserves_completed_stages_and_requires_retry(tmp_path) -> None:
    class Crash(BaseException):
        pass

    def crash(provider, material):
        raise Crash("simulated process death")

    responses = _normal_responses()
    responses["planning_v2_tasks:W1"] = [crash]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        with pytest.raises(Crash):
            await planning.prepare_run(bench, session)
        persisted_state = run.artifacts["planning_v2"]
        assert persisted_state["status"] == "running"
        assert all(code in persisted_state["stages"] for code in ("02", "03", "04"))
        run_id = run.id
        await bench.close()
        # New process/workbench restores snapshot and DB.
        restarted_bench = Workbench(
            Gateway(load_models(), V2Provider(_normal_responses())),
            RoleRegistry(load_roles()),
            tmp_path,
        )
        restored = restarted_bench.runs[run_id]
        state = restored.artifacts["planning_v2"]
        assert state["status"] == "interrupted"
        assert not any(gate["kind"] == "PLAN基线确认" for gate in restored.gates)
        failure_gate = next(gate for gate in reversed(restored.gates) if gate["kind"] == "文档检查失败")
        assert failure_gate["payload"]["retry"] == "plan"
        assert restored.tasks == {}
        assert project_workflow_projection(run=restored).stage == "blocked"
        provider2 = restarted_bench.gateway.provider
        result = await restarted_bench.resolve_gate(restored, failure_gate["id"], "approve", {})
        assert result["gate"]["kind"] == "PLAN基线确认"
        assert restored.tasks == {}
        keys_called = [item["key"] for item in provider2.seen]
        assert "planning_v2_understanding" not in keys_called
        assert "planning_v2_strategy" not in keys_called
        assert "planning_v2_packages" not in keys_called
        assert any(key.startswith("planning_v2_tasks:") for key in keys_called)
        assert restored.artifacts["planning_v2"]["status"] == "passed"
        assert restored.artifacts["planning_v2"]["current_plan_version"] == 1
        # Confirmation after restart creates tasks once; repeated confirm fails.
        gate = restored.gates[-1]
        await restarted_bench.resolve_gate(restored, gate["id"], "approve", {})
        assert len(restored.tasks) == 3
        await restarted_bench.close()
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_missing_design_capability_blocks_without_choosing_provider(tmp_path) -> None:
    spec = copy.deepcopy(SPEC)
    spec["features"].append(
        {
            "code": "F2",
            "kind": "功能",
            "title": "在线支付",
            "story": "学生在线支付费用",
            "scenario": "S1",
            "priority": "P0",
            "impact": "完成付款",
            "acceptance": ["支付成功后订单标记已支付"],
            "manual": [False],
            "sources": ["已批准的需求规格"],
            "out_of_scope": False,
        }
    )
    app, bench, provider = _app(tmp_path, {})
    client, session, run = await _seed_planning_v2(app, bench, spec=spec)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "blocked"
        assert state["blocked_stage"] == "02"
        assert provider.seen == []  # no provider or payment vendor chosen
        assert "plan" not in run.artifacts
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        gate = run.gates[-1]
        assert gate["kind"] == "文档检查失败"
        assert gate["payload"]["retry"] == "plan"
        assert gate["payload"]["blocked_stage"] == "02"
        blocker = gate["payload"]["blockers"][0]
        assert blocker["code"] == "missing_design_support"
        assert "F2" in " ".join(blocker["evidence"])
        assert blocker["needed"] and blocker["owner"]
        assert state["blockers"][0]["requirement_code"] == "F2"
        assert project_workflow_projection(run=run).stage == "blocked"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_sparse_reviews_missing_required_evidence_do_not_open_plan_gate(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_06_product"] = [
        {
            "plan_version": 1,
            "verdict": "pass",
            "findings": [],
            "coverage": [
                {"acceptance_index": "AC-001", "requirement_code": "F1", "status": "完整"},
                {"acceptance_index": "AC-002", "requirement_code": "F1", "status": "完整"},
            ],
        }
    ]
    responses["planning_v2_07_technical"] = [
        {
            "plan_version": 1,
            "verdict": "pass",
            "findings": [],
            "coverage": [
                {
                    "category": "关键依赖",
                    "check_object": "入口",
                    "basis": "已看",
                    "conclusion": "通过",
                    "task_codes": [],
                }
            ],
        }
    ]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] in {"blocked", "failed"}, state.get("message")
        assert run.tasks == {}
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        serialized = json.dumps(state, ensure_ascii=False)
        assert "判断依据" in serialized or "judgment_basis" in serialized
        assert "共享资源" in serialized
        # Validation failures must not silently accept the sparse reports.
        assert any(item["status"] != "completed" for item in (state.get("reviews") or {}).values() if isinstance(item, dict))
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_review_validators_reject_missing_tasks_and_unexplained_not_applicable(tmp_path) -> None:
    responses = _normal_responses()
    responses["planning_v2_06_product"] = [
        _product_review(
            coverage=[
                _product_coverage(
                    "AC-001",
                    implementation=[],
                    verification=[],
                    manual_steps=[],
                ),
                _product_coverage(
                    "AC-002",
                    implementation=[],
                    verification=[],
                    manual_steps=[],
                ),
            ]
        )
    ]
    responses["planning_v2_07_technical"] = [
        _technical_review(
            coverage=[
                _technical_coverage(
                    "关键依赖",
                    "W2 消费 W1 的记录文件",
                    "任务依赖声明了 W1 到 W2 的文件交付",
                    applicable=False,
                    reason="",
                ),
                _technical_coverage(
                    "共享资源",
                    "三个任务的 write_set",
                    "写入文件无交集，不存在共享写资源冲突",
                ),
                _technical_coverage(
                    "接口一致性",
                    "C1 记录读写接口",
                    "W1 提供字段与 W3 消费字段保持一致",
                ),
                _technical_coverage(
                    "验收可执行性",
                    "W2-01 与 W3-01 验收命令",
                    "验收只引用自身或上游已产出文件",
                ),
                _technical_coverage(
                    "集成与交付路径",
                    "W1 输出到 W3 页面入口",
                    "任务输出和 handoff 覆盖交付入口链路",
                ),
            ]
        )
    ]
    app, bench, provider = _app(tmp_path, responses)
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "blocked"
        assert not any(gate["kind"] == "PLAN基线确认" for gate in run.gates)
        serialized = json.dumps(state, ensure_ascii=False)
        assert "缺少对应实现任务" in serialized
        assert "缺少对应测试任务" in serialized
        assert "未说明原因" in serialized
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_planning_v2_normal_flow_creates_pending_plan_without_tasks(tmp_path) -> None:
    app, bench, provider = _app(tmp_path, _normal_responses())
    client, session, run = await _seed_planning_v2(app, bench)
    try:
        await planning.prepare_run(bench, session)
        state = run.artifacts["planning_v2"]
        assert state["status"] == "passed", state
        assert state["final_plan_version"] == 1
        assert state["reviews"]["product"]["output"]["verdict"] == "pass"
        assert state["reviews"]["technical"]["output"]["verdict"] == "pass"
        assert run.artifacts["planning_version"] == 2
        assert run.tasks == {}
        gate = run.gates[-1]
        assert gate["kind"] == "PLAN基线确认"
        assert gate["status"] == "pending"
        assert gate["payload"]["planning_version"] == 2
        assert gate["payload"]["plan_version"] == 1
        assert gate["payload"]["planning_v2"]["reviews"]["product"]["verdict"] == "pass"
        # Prompt assembly order and verbatim loading from disk are checkable.
        bundle = planning_v2.load_prompt_bundle()
        for seen in provider.seen:
            if seen["operation"].startswith("planning_v2_"):
                assert bundle.texts["01"].strip() in seen["system"]
        understanding_call = next(item for item in provider.seen if item["key"] == "planning_v2_understanding")
        assert "Leader" in understanding_call["system"]
        assert understanding_call["system"].index(bundle.texts["01"].strip()) < understanding_call["system"].index(
            bundle.texts["02"].strip()
        )
        assert "schema" in understanding_call["material"]
        product_call = next(item for item in provider.seen if item["key"] == "planning_v2_06_product")
        assert "产品经理" in product_call["system"]
        assert "你是 Leader" not in product_call["system"]
        technical_call = next(item for item in provider.seen if item["key"] == "planning_v2_07_technical")
        assert "后端" in technical_call["system"]
        assert "technical_review" not in product_call["material"]
        assert "product_review" not in technical_call["material"]
        assert project_workflow_projection(run=run).stage == "plan_pending"
        assert run.artifacts["planning_v2"]["versions"]["1"]["storage_path"]
        assert (tmp_path / "runs" / run.id / "planning" / "plan-v1.json").is_file()
        manifest = state["manifest"]
        assert manifest["approved_document_sha256"]["decision_package"] == "d" * 64
        assert manifest["approved_document_sha256"]["spec"]
        assert manifest["approved_document_sha256"]["design"]
        assert set(manifest["role_versions"]) == {"leader", "product_reviewer", "technical_reviewer"}
        assert manifest["prompt_versions"]["01"]["sha256"]
        assert manifest["model_config"]["slots"]
        assert manifest["policy_limits"]["capacity_points"] == 600
        assert manifest["authorized_repo_evidence_version"] == "unknown:unauthorized"
        stage = state["stages"]["02"]
        assert stage["input_version"] == 1 and stage["input_digest"]
        assert stage["duration_ms"] >= 0 and "usage" in stage and "retries" in stage
        assert stage["failed_reason"] == ""
        package = state["packages"]["W1"]
        assert package["input_version"] == 1 and package["input_digest"]
        assert package["status"] == "completed" and "usage" in package
        # Reviewer private memory isolation and missing role failure are covered below.
        # Confirm plan: tasks appear only after human confirmation.
        await bench.resolve_gate(run, gate["id"], "approve", {})
        assert run.tasks
        assert set(run.tasks) == {"W1-01", "W2-01", "W3-01"}
        assert all(task["state"] in {"pending", "ready"} for task in run.tasks.values())
        assert ("W3-01" in run.tasks["W2-01"]["card"]["depends_on"]) is False
        assert "W1-01" in run.tasks["W2-01"]["card"]["depends_on"]
        assert "W1-01" in run.tasks["W3-01"]["card"]["depends_on"]
        # Double-review pass did not grant execution authorization.
        from app.errors import GrantRejected

        with pytest.raises(GrantRejected):
            await bench.schedule_once(run)
        assert all(task["state"] in {"pending", "ready"} for task in run.tasks.values())
    finally:
        await client.aclose()
