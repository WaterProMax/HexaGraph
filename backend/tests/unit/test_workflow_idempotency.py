"""Card 4: planning / approval / schedule idempotency and durable bindings."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agents.runtime import RoleRegistry
from app.discussion import planning
from app.discussion.models import DecisionPackage, DiscussionBudget, DiscussionSession
from app.discussion.session_store import DiscussionSessionStore
from app.errors import ValidationFailed
from app.execution.baseline import canonical_artifact_bytes, hash_artifact
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.services.runtime import RunState, Workbench
from app.settings import load_models, load_roles


def _bench(tmp_path) -> Workbench:
    return Workbench(
        Gateway(load_models(), ScriptedProvider([])),
        RoleRegistry(load_roles()),
        tmp_path,
        execution_policy=ExecutionPolicy(simulated=True),
    )


def _record(*, project_id: str = "P1", session_id: str = "S-1") -> DiscussionSession:
    return DiscussionSession(
        session_id=session_id,
        project_id=project_id,
        leader_bot_id="B1",
        participant_bot_ids=["B1"],
        status="approved",
        current_round=1,
        budget=DiscussionBudget(),
        requirement_snapshot_hash="h" * 64,
        requirement_text="需求",
        decision_package=DecisionPackage(
            decision_id="D-1",
            session_id=session_id,
            requirement_snapshot_hash="h" * 64,
            proposal_ids=[],
            dissent_items=[],
            hard_gate_summary={},
            body_md="# 需求",
            sha256="d" * 64,
        ),
    )


class _Doc:
    def model_dump(self) -> dict:
        return {}


def _stub_design(monkeypatch, bench) -> dict:
    calls = {"n": 0}

    async def fake_structure_spec(bench, record):
        calls["n"] += 1
        await asyncio.sleep(0.01)
        return _Doc()

    async def fake_run_design(run):
        spec = {
            "chapters": ["用户与场景", "功能", "非功能需求", "还没定的问题", "附录"],
            "features": [
                {
                    "code": "F1",
                    "kind": "功能",
                    "title": "离线查看",
                    "scenario": "S1",
                    "priority": "P0",
                    "impact": "核心",
                    "acceptance": ["断网可看"],
                    "sources": ["已批准的需求规格"],
                }
            ],
            "nonfunc": [],
            "scenarios": [{"code": "S1"}],
            "out_of_scope": [],
            "open_questions": [],
            "review_followup": [],
        }
        design = {
            "chapters": ["概述", "模块", "接口", "数据", "决策", "预案", "附录"],
            "modules": [
                {
                    "code": "M1",
                    "name": "离线查看",
                    "responsibility": "查看离线作业",
                    "sources": ["F1"],
                    "provides": [],
                    "depends_on": [],
                    "data": [],
                }
            ],
            "interfaces": [],
            "data": [],
            "decisions": [],
            "contingencies": [],
            "appendix": "",
        }
        reviews = [
            {
                "reviewer": "架构评审",
                "dimension": "架构一致性",
                "score": 5,
                "opinions": [],
                "role": "review_arch",
            },
            {
                "reviewer": "质量评审",
                "dimension": "实现质量",
                "score": 5,
                "opinions": [],
                "role": "review_quality",
            },
        ]
        run.artifacts["spec"] = spec
        run.artifacts["design"] = design
        run.artifacts["design_reviews"] = reviews
        run.artifacts["design_review_pass"] = True
        gate = {
            "id": f"G-{run.artifacts.get('design_attempt')}",
            "kind": "DESIGN基线确认",
            "status": "pending",
            "payload": {
                "design": design,
                "reviews": reviews,
                "attempt": int(run.artifacts.get("design_attempt") or 0),
            },
        }
        run.gates.append(gate)
        run.status = "waiting"
        return {"status": "need_human", "gate": gate}

    monkeypatch.setattr(planning, "structure_spec", fake_structure_spec)
    monkeypatch.setattr(bench, "run_design", fake_run_design)
    return calls


async def _seed(bench: Workbench, record: DiscussionSession) -> None:
    async with bench.db_session() as session:
        await DiscussionSessionStore(session).create(record)
        await session.commit()


@pytest.mark.asyncio
async def test_concurrent_design_creates_one_run(tmp_path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    calls = _stub_design(monkeypatch, bench)
    record = _record()
    await _seed(bench, record)

    (first, first_started), (second, second_started) = await asyncio.gather(
        planning.prepare_design_run(bench, record), planning.prepare_design_run(bench, record)
    )
    await planning.wait_discussion_design(bench, first)

    assert first == second == planning.run_id_for(record.session_id)
    assert first_started is True
    assert second_started is False
    assert calls["n"] == 1
    assert list(bench.runs) == [first]
    assert bench.runs[first].engine.current == "5"


@pytest.mark.asyncio
async def test_restart_reuses_persisted_design_run(tmp_path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    calls = _stub_design(monkeypatch, bench)
    record = _record()
    await _seed(bench, record)
    run_id, started = await planning.prepare_design_run(bench, record)
    assert started is True
    await planning.wait_discussion_design(bench, run_id)
    await bench.close()

    restored = _bench(tmp_path)
    _stub_design(monkeypatch, restored)
    again, again_started = await planning.prepare_design_run(restored, record)

    assert again == run_id
    assert again_started is False
    assert calls["n"] == 1
    assert run_id in restored.runs
    assert restored.runs[run_id].artifacts["discussion_session_id"] == record.session_id


@pytest.mark.asyncio
async def test_existing_run_for_another_project_is_rejected(tmp_path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    _stub_design(monkeypatch, bench)
    record = _record(project_id="P1")
    await _seed(bench, record)
    bench.runs[planning.run_id_for(record.session_id)] = RunState(
        id=planning.run_id_for(record.session_id), project_id="P2", idea="other"
    )

    with pytest.raises(ValidationFailed):
        await planning.prepare_design_run(bench, record)
    with pytest.raises(ValidationFailed):
        await planning.prepare_run(bench, record)


@pytest.mark.asyncio
async def test_active_design_can_be_interrupted_and_retried_without_waiting(tmp_path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    record = _record()
    await _seed(bench, record)
    entered = asyncio.Event()
    calls = {"design": 0}

    async def fake_structure_spec(_bench, _record):
        return _Doc()

    async def fake_run_design(run):
        calls["design"] += 1
        if calls["design"] == 1:
            entered.set()
            await asyncio.Event().wait()
        gate = {"id": "G-current", "kind": "DESIGN基线确认", "status": "pending", "payload": {}}
        run.gates.append(gate)
        run.status = "waiting"
        return {"status": "need_human", "gate": gate}

    monkeypatch.setattr(planning, "structure_spec", fake_structure_spec)
    monkeypatch.setattr(bench, "run_design", fake_run_design)
    run_id, started = await planning.prepare_design_run(bench, record)
    assert started is True
    await asyncio.wait_for(entered.wait(), timeout=1)

    reused, reused_started = await planning.prepare_design_run(bench, record)
    assert reused == run_id
    assert reused_started is False

    retried, retry_started = await planning.prepare_design_run(bench, record, retry=True)
    assert retried == run_id
    assert retry_started is True
    await planning.wait_discussion_design(bench, run_id)

    assert calls["design"] == 2
    assert bench.runs[run_id].artifacts["design_attempt"] == 2
    assert bench.runs[run_id].artifacts["design_progress"]["status"] == "awaiting_confirmation"


@pytest.mark.asyncio
async def test_stale_blocked_design_without_pending_gate_is_retryable(tmp_path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    record = _record()
    await _seed(bench, record)
    _stub_design(monkeypatch, bench)
    run_id = planning.run_id_for(record.session_id)
    run = bench.create_discussion_design_run(record, None, run_id)
    run.status = "waiting"
    run.artifacts["design_attempt"] = 1
    run.artifacts["design_progress"] = {
        "status": "blocked",
        "step": "review_arch",
        "attempt": 1,
        "message": "设计评审需要人工处理",
        "error_category": "design_review_blocked",
    }
    run.gates.append({"id": "G-cr", "kind": "变更决定", "status": "rejected", "payload": {}})

    _, plain = await planning.prepare_design_run(bench, record)
    assert plain is False
    _, retry = await planning.prepare_design_run(bench, record, retry=True)
    assert retry is True
    await planning.wait_discussion_design(bench, run_id)
    assert run.artifacts["design_attempt"] == 2
    assert run.artifacts["design_progress"]["status"] == "awaiting_confirmation"


@pytest.mark.asyncio
async def test_events_only_design_restores_as_retryable_failure(tmp_path, monkeypatch) -> None:
    record = _record()
    run_id = planning.run_id_for(record.session_id)
    folder = tmp_path / "runs" / run_id
    folder.mkdir(parents=True)
    (folder / "events.jsonl").write_text(json.dumps({
        "seq": 1,
        "kind": "design.started",
        "payload": {
            "project_id": record.project_id,
            "session_id": record.session_id,
            "attempt": 1,
            "idea": record.requirement_text,
        },
    }) + "\n", encoding="utf-8")

    restored = _bench(tmp_path)
    await _seed(restored, record)
    run = restored.runs[run_id]
    assert run.project_id == record.project_id
    assert run.artifacts["design_progress"]["status"] == "failed"
    assert (folder / "snapshot.json").exists()

    _stub_design(monkeypatch, restored)
    _, plain_started = await planning.prepare_design_run(restored, record)
    assert plain_started is False
    _, retry_started = await planning.prepare_design_run(restored, record, retry=True)
    assert retry_started is True
    await planning.wait_discussion_design(restored, run_id)
    assert run.artifacts["design_attempt"] == 2
    assert run.gates[-1]["kind"] == "DESIGN基线确认"
    assert run.engine.current == "5"
    assert run.execution_profile == "legacy"

    async def fake_generate_plan(run_state):
        run_state.artifacts["plan"] = {"tasks": [], "work_packages": []}
        return restored._gate(run_state, "PLAN基线确认", {"plan": run_state.artifacts["plan"]})

    monkeypatch.setattr(restored, "_generate_plan", fake_generate_plan)
    await restored.resolve_gate(run, run.gates[-1]["id"], "approve", {})
    assert run.gates[-2]["status"] == "approved"
    assert run.engine.current == "6"
    assert run.gates[-1]["kind"] == "PLAN基线确认"


@pytest.mark.asyncio
async def test_orphan_design_events_do_not_create_empty_active_run(tmp_path, monkeypatch) -> None:
    record = _record()
    run_id = planning.run_id_for(record.session_id)
    folder = tmp_path / "runs" / run_id
    folder.mkdir(parents=True)
    (folder / "events.jsonl").write_text(json.dumps({
        "seq": 1, "kind": "design.started", "payload": {"attempt": 1},
    }) + "\n", encoding="utf-8")

    restored = _bench(tmp_path)
    assert run_id not in restored.runs
    assert not (folder / "snapshot.json").exists()

    _stub_design(monkeypatch, restored)
    created, started = await planning.prepare_design_run(restored, record)
    assert created == run_id
    assert started is True
    await planning.wait_discussion_design(restored, run_id)
    assert restored.runs[run_id].project_id == record.project_id
    assert restored.runs[run_id].artifacts["discussion_session_id"] == record.session_id


@pytest.mark.asyncio
async def test_plan_requires_design_run_and_baseline(tmp_path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    _stub_design(monkeypatch, bench)
    record = _record()
    await _seed(bench, record)

    # 没有设计运行：/plan 拒绝。
    with pytest.raises(ValidationFailed):
        await planning.prepare_run(bench, record)

    run_id, started = await planning.prepare_design_run(bench, record)
    assert started is True
    await planning.wait_discussion_design(bench, run_id)
    run = bench.runs[run_id]
    # 设计运行存在但 DESIGN 基线未确认：仍拒绝。
    with pytest.raises(ValidationFailed):
        await planning.prepare_run(bench, record)

    run.approved_baseline_hashes["DESIGN"] = "x" * 64

    async def fake_generate_plan(run_state):
        run_state.artifacts["plan"] = {"tasks": [], "work_packages": []}
        return {"status": "need_human"}

    monkeypatch.setattr(bench, "_generate_plan", fake_generate_plan)
    assert await planning.prepare_run(bench, record) == run_id
    # 幂等：已有计划直接返回。
    assert await planning.prepare_run(bench, record) == run_id


@pytest.mark.asyncio
async def test_plan_approval_records_actor_and_bindings(tmp_path) -> None:
    bench = _bench(tmp_path)
    run = bench.create_run("P1", "idea")
    run.artifacts["discussion_session_id"] = "S-1"
    run.artifacts["design"] = {}
    run.artifacts["plan"] = {"tasks": [], "work_packages": []}
    run.engine.current = "6"
    gate = {"id": "G-P", "kind": "PLAN基线确认", "status": "pending", "payload": {}}
    run.gates.append(gate)

    await bench.resolve_gate(run, "G-P", "approve", {}, actor="leader-bot")

    assert gate["resolved_by"] == "leader-bot"
    assert gate["resolved_at"]
    approval = run.artifacts["approvals"][-1]
    assert approval["kind"] == "PLAN基线确认"
    assert approval["actor"] == "leader-bot"
    assert approval["project_id"] == "P1"
    assert approval["run_id"] == run.id
    assert approval["session_id"] == "S-1"
    assert approval["approved_baseline_hashes"]["PLAN"] == hash_artifact(run.artifacts["plan"])


@pytest.mark.asyncio
async def test_concurrent_gate_resolve_advances_once(tmp_path) -> None:
    bench = _bench(tmp_path)
    run = bench.create_run("P1", "idea")
    run.artifacts["design"] = {}
    run.artifacts["plan"] = {"tasks": [], "work_packages": []}
    run.engine.current = "6"
    run.gates.append({"id": "G-P", "kind": "PLAN基线确认", "status": "pending", "payload": {}})

    results = await asyncio.gather(
        bench.resolve_gate(run, "G-P", "approve", {}, actor="a"),
        bench.resolve_gate(run, "G-P", "approve", {}, actor="b"),
        return_exceptions=True,
    )

    assert sum(1 for item in results if isinstance(item, ValidationFailed)) == 1
    assert len(run.artifacts["approvals"]) == 1


@pytest.mark.asyncio
async def test_concurrent_schedule_dispatches_once(tmp_path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    run = bench.create_run("P1", "idea")
    run.artifacts["plan"] = {
        "tasks": [
            {
                "code": "T-01",
                "title": "t",
                "kind": "impl",
                "module": "M1",
                "sources": ["F1"],
                "description": "d",
                "write_set": ["a.py"],
                "outputs": ["a.py"],
                "acceptance": [{"cmd": ["python", "-c", "print(1)"], "pass_criteria": "ok", "from_criterion": "F1"}],
                "depends_on": [],
                "points": 1,
                "priority": "P0",
                "role": "coder",
                "budget": {},
            }
        ],
        "work_packages": [],
    }
    bench._materialize_tasks(run)
    calls = {"n": 0}

    async def fake_execute(run_state, code):
        calls["n"] += 1
        await asyncio.sleep(0.01)
        run_state.tasks[code]["state"] = "done"
        return {"state": "done"}

    monkeypatch.setattr(bench, "execute_task", fake_execute)

    await asyncio.gather(bench.schedule_once(run), bench.schedule_once(run))

    assert calls["n"] == 1


def test_baseline_hash_is_stable_and_canonical() -> None:
    left = {"b": 1, "a": [1, 2, {"y": True, "x": None}]}
    right = {"a": [1, 2, {"x": None, "y": True}], "b": 1}
    assert hash_artifact(left) == hash_artifact(left)
    assert hash_artifact(left) == hash_artifact(right)
    assert canonical_artifact_bytes(left) == canonical_artifact_bytes(right)
    assert json.loads(canonical_artifact_bytes(left)) == left


@pytest.mark.parametrize("cr_attempt,expected", [(None, "failed"), (1, "failed"), (0, "blocked")])
def test_restore_reconciles_failed_approved_design_cr_without_model_calls(tmp_path, cr_attempt, expected) -> None:
    bench = _bench(tmp_path)
    run = bench.create_run("P1", "idea")
    run.engine.current = "5"
    run.status = "waiting"
    run.artifacts.update(
        discussion_session_id="S-1", design_attempt=1,
        design_progress={"status": "blocked", "attempt": 1, "step": "review_quality"},
    )
    cr = {"code": "CR-01", "status": "rewrite_failed", "errors": ["至少要有一个 P0 功能"]}
    if cr_attempt is not None:
        cr["design_attempt"] = cr_attempt
    run.crs.append(cr)
    run.gates.append({"id": "G-CR", "kind": "变更决定", "status": "approved", "payload": {"cr": cr}})
    bench._persist_snapshot(run)

    restored = _bench(tmp_path)
    saved = restored.runs[run.id]
    assert saved.artifacts["design_progress"]["status"] == expected
    assert saved.gates[0]["status"] == "approved"
    assert saved.approved_baseline_hashes == {}
    assert saved.artifacts["design_attempt"] == 1
    assert restored.gateway.provider.queue == []
    if expected == "failed":
        assert saved.status == "stopped"
        assert saved.artifacts["design_progress"]["errors"] == ["至少要有一个 P0 功能"]
        assert saved.artifacts["design_progress"]["error_category"] == "design_review_cr_rewrite_failed"
        again = _bench(tmp_path).runs[run.id]
        assert again.artifacts["design_progress"] == saved.artifacts["design_progress"]


@pytest.mark.parametrize("pending_candidate", [False, True])
def test_restore_handles_cr_approval_saved_before_rewrite_result(tmp_path, pending_candidate) -> None:
    bench = _bench(tmp_path)
    run = bench.create_run("P1", "idea")
    run.engine.current = "5"
    run.status = "waiting"
    run.artifacts.update(
        discussion_session_id="S-1", design_attempt=1,
        design_progress={"status": "blocked", "attempt": 1, "step": "review_quality"},
    )
    cr = {"code": "CR-01", "status": "analyzed"}
    run.crs.append(cr)
    run.gates.append({"id": "G-CR", "kind": "变更决定", "status": "approved", "payload": {"cr": cr}})
    if pending_candidate:
        run.gates.append({"id": "G-CANDIDATE", "kind": "PLAN基线确认", "status": "pending", "payload": {}})
    bench._persist_snapshot(run)

    saved = _bench(tmp_path).runs[run.id]
    progress = saved.artifacts["design_progress"]
    assert progress["status"] == ("blocked" if pending_candidate else "failed")
    if not pending_candidate:
        assert progress["error_category"] == "design_review_cr_interrupted"
        assert "结果未保存" in progress["message"]
    assert saved.gates[0]["status"] == "approved"
    assert saved.approved_baseline_hashes == {}
