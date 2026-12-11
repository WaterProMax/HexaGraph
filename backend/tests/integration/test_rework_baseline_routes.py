"""RW-08: baseline rework must go through a frozen candidate/CR."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles

EVIDENCE = "file://logs/plan.log"


def _bench(tmp_path: Path, provider: ScriptedProvider) -> Workbench:
    return Workbench(
        Gateway(load_models(), provider),
        RoleRegistry(load_roles()),
        tmp_path,
        execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True),
    )


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


def _card(code: str, kind: str, *, depends_on: list[str] | None = None) -> TaskCard:
    return TaskCard.model_validate(
        {
            "code": code,
            "title": code,
            "kind": kind,
            "module": "M1",
            "sources": ["F1"],
            "description": "d",
            "write_set": [f"src/{code.lower()}.py"],
            "outputs": [f"src/{code.lower()}.py"],
            "acceptance": [
                AcceptanceCheck(
                    cmd=["python", "-m", "pytest", f"tests/test_{code.lower()}.py", "-q"],
                    pass_criteria="ok",
                    from_criterion="F1",
                )
            ],
            "depends_on": list(depends_on or []),
            "points": 2,
            "priority": "P0",
            "role": "tester" if kind == "test" else "coder",
            "budget": Budget(),
        }
    )


def _spec() -> dict:
    return {
        "features": [
            {
                "code": "F1",
                "kind": "功能",
                "title": "查询",
                "story": "用户查询",
                "scenario": "S1",
                "priority": "P0",
                "impact": "查询结果",
                "acceptance": ["返回结果"],
                "manual": [False],
                "sources": ["初步做法"],
            },
            {
                "code": "F2",
                "kind": "功能",
                "title": "无关功能",
                "story": "保持不变",
                "scenario": "S1",
                "priority": "P2",
                "impact": "无",
                "acceptance": ["不变"],
                "manual": [False],
                "sources": ["初步做法"],
            }
        ],
        "nonfunc": [],
        "scenarios": [{"code": "S1", "title": "查询场景"}],
        "out_of_scope": [],
        "open_questions": [],
        "review_followup": [],
        "chapters": [],
    }


def _design() -> dict:
    return {
        "modules": [
            {
                "code": "M1",
                "name": "查询模块",
                "responsibility": "处理查询",
                "sources": ["F1"],
                "provides": [],
                "depends_on": [],
                "data": [],
            },
            {
                "code": "M2",
                "name": "无关模块",
                "responsibility": "保持不变",
                "sources": ["F2"],
                "provides": [],
                "depends_on": [],
                "data": [],
            },
        ],
        "interfaces": [
            {
                "code": "C1",
                "provider": "M1",
                "consumers": ["M2"],
                "inputs": [],
                "outputs": [],
                "errors": [],
            }
        ],
        "data": [],
        "decisions": [],
        "contingencies": [],
        "chapters": [],
        "appendix": "",
    }


def _run(bench: Workbench):
    project = bench.create_project("baseline-route")
    run = bench.create_run(project["id"], "idea")
    run.artifacts["spec"] = _spec()
    run.artifacts["design"] = _design()
    run.artifacts["plan"] = TaskGraph(
        tasks=[_card("T-01", "impl"), _card("T-02", "test")]
    ).model_dump()
    for key in ("SPEC", "DESIGN", "PLAN"):
        bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
    bench._materialize_tasks(run)
    for task in run.tasks.values():
        task["state"] = "done"
        task["evidence"] = [{"kind": "command", "summary": "ok", "path": EVIDENCE}]
    return run


async def _report(client: AsyncClient, run, *, kind: str, target: dict) -> dict:
    res = await client.post(
        f"/api/runs/{run.id}/problems",
        json={
            "kind": kind,
            "title": "计划漏依赖",
            "detail": "T-02 没有依赖 T-01，导致测试先于实现",
            "severity": "major",
            "task_code": target["id"] if target["kind"] == "task" else "",
            "source_refs": [target],
            "evidence_refs": [EVIDENCE],
            "signature": f"sig-{kind}-{target['id']}",
        },
        headers={"X-Bot-Id": "reviewer"},
    )
    assert res.status_code == 201, res.text
    return res.json()


async def _diagnose(client: AsyncClient, problem_id: str, *, kind: str, target: dict) -> dict:
    res = await client.post(
        f"/api/problems/{problem_id}/diagnoses",
        json={
            "candidate_kind": kind,
            "violations": ["PLAN 缺少 T-02 -> T-01 依赖"],
            "target_candidates": [target],
            "facts": ["T-02 在 T-01 完成前可调度"],
            "bot_id": "reviewer",
            "model_ref": "bot:reviewer",
        },
        headers={"X-Bot-Id": "reviewer"},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _candidate_gate(run, candidate_id: str):
    return next(
        gate
        for gate in run.gates
        if gate.get("kind") == "PLAN基线确认"
        and (gate.get("payload") or {}).get("candidate_id") == candidate_id
    )


@pytest.mark.asyncio
async def test_plan_rework_creates_local_candidate_and_requires_adoption(tmp_path) -> None:
    provider = ScriptedProvider()
    bench = _bench(tmp_path, provider)
    run = _run(bench)
    # create_run seeds the default study-room demo; this test scripts only the
    # one decomposer response it needs.
    provider.queue.clear()
    old_plan = TaskGraph.model_validate(run.artifacts["plan"]).model_dump()
    old_hashes = dict(run.approved_baseline_hashes)
    app = create_app()
    app.state.workbench = bench
    try:
        async with _client(app) as client:
            problem = (await _report(client, run, kind="plan_gap", target={"kind": "task", "id": "T-02"}))["problem"]
            diagnosed = await _diagnose(client, problem["problem_id"], kind="plan_gap", target={"kind": "task", "id": "T-02"})
            assert diagnosed["plan"]["route"] == "plan_rework", diagnosed
            # The decomposer returns only the changed card; the service must
            # splice it into the old plan and keep T-01 identical.
            provider.push(
                TaskGraph(tasks=[_card("T-01", "impl"), _card("T-02", "test", depends_on=["T-01"])]).model_dump()
            )
            decided = await client.post(
                f"/api/problems/{problem['problem_id']}/decisions",
                json={
                    "decision": "approve",
                    "reason": "补上缺失依赖",
                    "expected_revision": diagnosed["problem"]["revision"],
                    "target_refs": [{"kind": "task", "id": "T-02"}],
                },
                headers={"X-Actor": "owner"},
            )
            assert decided.status_code == 201, decided.text
            candidate_id = decided.json()["decision"]["candidate_id"]
            problem_revision = decided.json()["problem"]["revision"]
            assert candidate_id
            assert run.artifacts["plan"] == old_plan
            assert run.approved_baseline_hashes == old_hashes
            pending = run.artifacts["workflow_candidates"][candidate_id]
            assert pending["status"] == "pending"
            assert pending["rework_problem_id"] == problem["problem_id"]

            blocked = await client.post(
                f"/api/problems/{problem['problem_id']}/execute",
                json={"expected_revision": decided.json()["problem"]["revision"], "idempotency_key": "before-adopt"},
                headers={"X-Actor": "owner"},
            )
            assert blocked.status_code == 409, blocked.text

            gate = _candidate_gate(run, candidate_id)
            adopted = await bench.resolve_gate(
                run, gate["id"], "approve", {}, actor="owner", expected_revision=run.revision
            )
            assert adopted["status"] == "adopted"
            plan = TaskGraph.model_validate(run.artifacts["plan"])
            cards = {card.code: card for card in plan.tasks}
            assert cards["T-01"] == _card("T-01", "impl")
            assert cards["T-02"].depends_on == ["T-01"]
            # Only PLAN changed.
            assert run.approved_baseline_hashes["PLAN"] != old_hashes["PLAN"]
            assert run.approved_baseline_hashes["SPEC"] == old_hashes["SPEC"]
            assert run.approved_baseline_hashes["DESIGN"] == old_hashes["DESIGN"]

            assert run.paused is False
            executed = await client.post(
                f"/api/problems/{problem['problem_id']}/execute",
                json={"expected_revision": problem_revision, "idempotency_key": "after-adopt"},
                headers={"X-Actor": "owner"},
            )
            assert executed.status_code == 202, executed.text
            assert executed.json()["execution"]["candidate_id"] == candidate_id
    finally:
        await bench.close()


@pytest.mark.asyncio
async def test_spec_rework_creates_cr_then_linked_candidate(tmp_path) -> None:
    provider = ScriptedProvider()
    bench = _bench(tmp_path, provider)
    run = _run(bench)
    provider.queue.clear()
    run.trace.link("F1", "T-01", "definition")
    old_hashes = dict(run.approved_baseline_hashes)
    old_f2 = next(item for item in run.artifacts["spec"]["features"] if item["code"] == "F2")
    app = create_app()
    app.state.workbench = bench
    try:
        async with _client(app) as client:
            problem = (
                await _report(client, run, kind="spec_ambiguity", target={"kind": "SPEC", "id": "F1"})
            )["problem"]
            diagnosed = await _diagnose(
                client, problem["problem_id"], kind="spec_ambiguity", target={"kind": "SPEC", "id": "F1"}
            )
            assert diagnosed["plan"]["route"] == "spec_change", diagnosed
            decided = await client.post(
                f"/api/problems/{problem['problem_id']}/decisions",
                json={
                    "decision": "approve",
                    "reason": "澄清 F1",
                    "expected_revision": diagnosed["problem"]["revision"],
                    "target_refs": [{"kind": "SPEC", "id": "F1"}],
                },
                headers={"X-Actor": "owner"},
            )
            assert decided.status_code == 201, decided.text
            problem_revision = decided.json()["problem"]["revision"]
            assert decided.json()["decision"]["candidate_id"] == ""
            cr_gate = next(
                gate
                for gate in reversed(run.gates)
                if gate.get("kind") == "变更决定" and gate.get("status") == "pending"
            )
            cr_code = cr_gate["payload"]["cr"]["code"]
            assert run.artifacts["rework_cr_links"][problem["problem_id"]] == cr_code

            changed_spec = _spec()
            changed_spec["features"][0]["acceptance"] = ["返回稳定的结果"]
            provider.push(changed_spec)
            cr_result = await bench.resolve_gate(
                run,
                cr_gate["id"],
                "approve",
                {"decision": "批准", "reason": "澄清范围"},
                actor="owner",
                expected_revision=run.revision,
            )
            assert cr_result["status"] == "awaiting_baseline_reapproval", cr_result
            candidate_id = str(cr_result.get("candidate_id") or "")
            assert candidate_id
            assert run.artifacts["rework_candidate_links"][problem["problem_id"]] == candidate_id
            assert run.approved_baseline_hashes == old_hashes
            assert run.artifacts["spec"] == _spec()

            blocked = await client.post(
                f"/api/problems/{problem['problem_id']}/execute",
                json={"expected_revision": problem_revision, "idempotency_key": "before-spec-adopt"},
                headers={"X-Actor": "owner"},
            )
            assert blocked.status_code == 409, blocked.text

            gate = _candidate_gate(run, candidate_id)
            adopted = await bench.resolve_gate(
                run,
                gate["id"],
                "approve",
                {"acknowledge_spec_change": True, "reason": "接受需求澄清"},
                actor="owner",
                expected_revision=run.revision,
            )
            assert adopted["status"] == "adopted"
            features = {item["code"]: item for item in run.artifacts["spec"]["features"]}
            assert features["F1"]["acceptance"] == ["返回稳定的结果"]
            assert features["F2"] == old_f2
            assert run.approved_baseline_hashes["SPEC"] != old_hashes["SPEC"]
            assert run.approved_baseline_hashes["DESIGN"] == old_hashes["DESIGN"]
            assert run.approved_baseline_hashes["PLAN"] == old_hashes["PLAN"]

            executed = await client.post(
                f"/api/problems/{problem['problem_id']}/execute",
                json={"expected_revision": problem_revision, "idempotency_key": "after-spec-adopt"},
                headers={"X-Actor": "owner"},
            )
            assert executed.status_code == 202, executed.text
            assert executed.json()["execution"]["candidate_id"] == candidate_id
            assert executed.json()["problem"]["workflow_state"] in {"fixing", "reverifying"}
    finally:
        await bench.close()


@pytest.mark.asyncio
async def test_design_rework_preserves_unrelated_modules(tmp_path) -> None:
    provider = ScriptedProvider()
    bench = _bench(tmp_path, provider)
    run = _run(bench)
    provider.queue.clear()
    run.trace.link("M1", "T-02", "design_item → task")
    old_hashes = dict(run.approved_baseline_hashes)
    old_m2 = next(item for item in run.artifacts["design"]["modules"] if item["code"] == "M2")
    old_c1 = next(item for item in run.artifacts["design"]["interfaces"] if item["code"] == "C1")
    app = create_app()
    app.state.workbench = bench
    try:
        async with _client(app) as client:
            problem = (
                await _report(client, run, kind="design_gap", target={"kind": "DESIGN", "id": "M1"})
            )["problem"]
            diagnosed = await _diagnose(
                client, problem["problem_id"], kind="design_gap", target={"kind": "DESIGN", "id": "M1"}
            )
            assert diagnosed["plan"]["route"] == "design_change", diagnosed
            decided = await client.post(
                f"/api/problems/{problem['problem_id']}/decisions",
                json={
                    "decision": "approve",
                    "reason": "补设计接口",
                    "expected_revision": diagnosed["problem"]["revision"],
                    "target_refs": [{"kind": "DESIGN", "id": "M1"}],
                },
                headers={"X-Actor": "owner"},
            )
            assert decided.status_code == 201, decided.text
            problem_revision = decided.json()["problem"]["revision"]
            cr_gate = next(
                gate
                for gate in reversed(run.gates)
                if gate.get("kind") == "变更决定" and gate.get("status") == "pending"
            )
            changed_design = _design()
            changed_design["modules"][0]["responsibility"] = "处理稳定查询并校验"
            provider.push(changed_design)
            cr_result = await bench.resolve_gate(
                run,
                cr_gate["id"],
                "approve",
                {"decision": "批准", "reason": "补齐设计职责"},
                actor="owner",
                expected_revision=run.revision,
            )
            assert cr_result["status"] == "awaiting_baseline_reapproval", cr_result
            candidate_id = str(cr_result.get("candidate_id") or "")
            assert candidate_id
            gate = _candidate_gate(run, candidate_id)
            adopted = await bench.resolve_gate(
                run, gate["id"], "approve", {}, actor="owner", expected_revision=run.revision
            )
            assert adopted["status"] == "adopted"
            modules = {item["code"]: item for item in run.artifacts["design"]["modules"]}
            assert modules["M1"]["responsibility"] == "处理稳定查询并校验"
            assert modules["M2"] == old_m2
            interfaces = {item["code"]: item for item in run.artifacts["design"]["interfaces"]}
            assert interfaces["C1"] == old_c1
            assert run.approved_baseline_hashes["DESIGN"] != old_hashes["DESIGN"]
            assert run.approved_baseline_hashes["SPEC"] == old_hashes["SPEC"]
            assert run.approved_baseline_hashes["PLAN"] == old_hashes["PLAN"]

            executed = await client.post(
                f"/api/problems/{problem['problem_id']}/execute",
                json={"expected_revision": problem_revision, "idempotency_key": "after-design-adopt"},
                headers={"X-Actor": "owner"},
            )
            assert executed.status_code == 202, executed.text
            assert executed.json()["execution"]["candidate_id"] == candidate_id
    finally:
        await bench.close()


@pytest.mark.asyncio
async def test_rejected_plan_candidate_never_changes_baseline(tmp_path) -> None:
    provider = ScriptedProvider()
    bench = _bench(tmp_path, provider)
    run = _run(bench)
    provider.queue.clear()
    old_plan = TaskGraph.model_validate(run.artifacts["plan"]).model_dump()
    old_hashes = dict(run.approved_baseline_hashes)
    app = create_app()
    app.state.workbench = bench
    try:
        async with _client(app) as client:
            problem = (await _report(client, run, kind="plan_gap", target={"kind": "task", "id": "T-02"}))["problem"]
            diagnosed = await _diagnose(client, problem["problem_id"], kind="plan_gap", target={"kind": "task", "id": "T-02"})
            provider.push(
                TaskGraph(tasks=[_card("T-01", "impl"), _card("T-02", "test", depends_on=["T-01"])]).model_dump()
            )
            decided = await client.post(
                f"/api/problems/{problem['problem_id']}/decisions",
                json={
                    "decision": "approve",
                    "reason": "补上缺失依赖",
                    "expected_revision": diagnosed["problem"]["revision"],
                    "target_refs": [{"kind": "task", "id": "T-02"}],
                },
                headers={"X-Actor": "owner"},
            )
            assert decided.status_code == 201, decided.text
            candidate_id = decided.json()["decision"]["candidate_id"]
            gate = _candidate_gate(run, candidate_id)
            rejected = await bench.resolve_gate(
                run,
                gate["id"],
                "reject",
                {"reason": "不接受这个拆分"},
                actor="owner",
                expected_revision=run.revision,
            )
            assert rejected["status"] == "rejected"
            assert run.artifacts["plan"] == old_plan
            assert run.approved_baseline_hashes == old_hashes
            assert run.artifacts["workflow_candidates"][candidate_id]["status"] == "rejected"
            # Rejection releases the baseline pause and never unlocks execute.
            assert run.paused is False
            blocked = await client.post(
                f"/api/problems/{problem['problem_id']}/execute",
                json={"expected_revision": decided.json()["problem"]["revision"], "idempotency_key": "rejected"},
                headers={"X-Actor": "owner"},
            )
            assert blocked.status_code == 409, blocked.text
    finally:
        await bench.close()


@pytest.mark.asyncio
async def test_baseline_change_marks_old_grant_stale_and_blocks_execute(tmp_path) -> None:
    from tests.p1_support import make_grant, persist_granted_profile

    provider = ScriptedProvider()
    bench = _bench(tmp_path, provider)
    run = _run(bench)
    provider.queue.clear()
    await persist_granted_profile(bench, run, run.approved_baseline_hashes)
    await bench.add_grant(
        make_grant(run.id, ["T-01", "T-02"], hashes=run.approved_baseline_hashes)
    )
    app = create_app()
    app.state.workbench = bench
    try:
        async with _client(app) as client:
            problem = (await _report(client, run, kind="plan_gap", target={"kind": "task", "id": "T-02"}))["problem"]
            diagnosed = await _diagnose(client, problem["problem_id"], kind="plan_gap", target={"kind": "task", "id": "T-02"})
            provider.push(
                TaskGraph(tasks=[_card("T-01", "impl"), _card("T-02", "test", depends_on=["T-01"])]).model_dump()
            )
            decided = await client.post(
                f"/api/problems/{problem['problem_id']}/decisions",
                json={
                    "decision": "approve",
                    "reason": "补上缺失依赖",
                    "expected_revision": diagnosed["problem"]["revision"],
                    "target_refs": [{"kind": "task", "id": "T-02"}],
                },
                headers={"X-Actor": "owner"},
            )
            assert decided.status_code == 201, decided.text
            gate = _candidate_gate(run, decided.json()["decision"]["candidate_id"])
            adopted = await bench.resolve_gate(
                run, gate["id"], "approve", {}, actor="owner", expected_revision=run.revision
            )
            assert adopted["status"] == "adopted"
            grants = await bench.grants_for_run(run.id)
            assert grants[-1].status == "stale"
            blocked = await client.post(
                f"/api/problems/{problem['problem_id']}/execute",
                json={
                    "expected_revision": decided.json()["problem"]["revision"],
                    "idempotency_key": "stale-grant",
                },
                headers={"X-Actor": "owner"},
            )
            assert blocked.status_code == 403, blocked.text
            assert "authorization" in blocked.json()["detail"]
    finally:
        await bench.close()


@pytest.mark.asyncio
async def test_unlinked_candidate_cannot_unlock_rework_execute(tmp_path) -> None:
    provider = ScriptedProvider()
    bench = _bench(tmp_path, provider)
    run = _run(bench)
    provider.queue.clear()
    app = create_app()
    app.state.workbench = bench
    try:
        async with _client(app) as client:
            problem = (await _report(client, run, kind="plan_gap", target={"kind": "task", "id": "T-02"}))["problem"]
            diagnosed = await _diagnose(client, problem["problem_id"], kind="plan_gap", target={"kind": "task", "id": "T-02"})
            provider.push(
                TaskGraph(tasks=[_card("T-01", "impl"), _card("T-02", "test", depends_on=["T-01"])]).model_dump()
            )
            decided = await client.post(
                f"/api/problems/{problem['problem_id']}/decisions",
                json={
                    "decision": "approve",
                    "reason": "补上缺失依赖",
                    "expected_revision": diagnosed["problem"]["revision"],
                    "target_refs": [{"kind": "task", "id": "T-02"}],
                },
                headers={"X-Actor": "owner"},
            )
            assert decided.status_code == 201, decided.text
            # A different candidate changes PLAN too, but it is not linked to
            # this problem and therefore must not authorize its execution.
            unrelated = bench._create_candidate(
                run,
                {
                    "plan": TaskGraph(
                        tasks=[_card("T-01", "impl"), _card("T-02", "test", depends_on=["T-01"])]
                    ).model_dump()
                },
                ["PLAN"],
                source_kind="cr",
                mode="cr",
            )
            gate = _candidate_gate(run, unrelated["candidate_id"])
            adopted = await bench.resolve_gate(
                run, gate["id"], "approve", {}, actor="owner", expected_revision=run.revision
            )
            assert adopted["status"] == "adopted"
            blocked = await client.post(
                f"/api/problems/{problem['problem_id']}/execute",
                json={"expected_revision": decided.json()["problem"]["revision"], "idempotency_key": "unlinked"},
                headers={"X-Actor": "owner"},
            )
            assert blocked.status_code == 409, blocked.text
            assert "candidate" in blocked.json()["detail"]
    finally:
        await bench.close()
