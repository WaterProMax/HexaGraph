from __future__ import annotations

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

EVIDENCE = "file://logs/t01.log"


def _card(code: str) -> TaskCard:
    return TaskCard.model_validate(
        {
            "code": code,
            "title": code,
            "kind": "impl",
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
            "depends_on": [],
            "points": 2,
            "priority": "P0",
            "role": "coder",
            "budget": Budget(),
        }
    )


@pytest.fixture
async def app(tmp_path):
    app = create_app()
    app.state.workbench = Workbench(
        Gateway(load_models(), ScriptedProvider()),
        RoleRegistry(load_roles()),
        tmp_path,
        execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True),
    )
    await app.state.workbench._ensure_db()
    try:
        yield app
    finally:
        await app.state.workbench.close()


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


def _run(app, *, done: bool = True) -> str:
    bench = app.state.workbench
    project = bench.create_project("rework")
    run = bench.create_run(project["id"], "idea")
    run.artifacts["plan"] = TaskGraph(tasks=[_card("T-01")]).model_dump()
    bench._materialize_tasks(run)
    task = run.tasks["T-01"]
    if done:
        task["state"] = "done"
        task["evidence"] = [{"kind": "command", "summary": "ok", "path": EVIDENCE}]
    return run.id


def _body() -> dict:
    return {
        "kind": "implementation_defect",
        "title": "接口字段不一致",
        "detail": "实现与 C-02 不一致",
        "severity": "blocker",
        "task_code": "T-01",
        "source_refs": [{"kind": "task", "id": "T-01"}, {"kind": "check", "id": "T-01:0"}],
        "evidence_refs": [EVIDENCE],
        "signature": "sig-1",
    }


async def _report(client, run_id: str) -> dict:
    res = await client.post(f"/api/runs/{run_id}/problems", json=_body(), headers={"X-Bot-Id": "reviewer"})
    assert res.status_code == 201, res.text
    return res.json()


async def _diagnose(client, problem_id: str) -> dict:
    res = await client.post(
        f"/api/problems/{problem_id}/diagnoses",
        json={
            "candidate_kind": "implementation_defect",
            "violations": ["C-02 requires field id"],
            "target_candidates": [{"kind": "task", "id": "T-01"}],
            "facts": ["integration check failed: field id missing"],
            "bot_id": "reviewer",
            "model_ref": "bot:reviewer",
        },
        headers={"X-Bot-Id": "reviewer"},
    )
    assert res.status_code == 201, res.text
    return res.json()


@pytest.mark.asyncio
async def test_report_is_deduplicated_and_read_only_preview(app) -> None:
    run_id = _run(app)
    async with _client(app) as client:
        first = await _report(client, run_id)
        second = await _report(client, run_id)
        assert second["duplicate"] is True
        problem_id = first["problem"]["problem_id"]
        preview = await client.post(
            f"/api/problems/{problem_id}/route-preview",
            json={},
            headers={"X-Actor": "owner"},
        )
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body["read_only"] is True
        assert body["plan"]["route"] == "task_repair"
    async with app.state.workbench.db_session() as session:
        from app.workflow.rework.repository import ProblemRepository

        items = await ProblemRepository(session).list(run_id)
    assert len(items) == 1
    assert items[0].workflow_state == "reported"


@pytest.mark.asyncio
async def test_full_same_baseline_repair_and_reverification(app) -> None:
    run_id = _run(app)
    async with _client(app) as client:
        reported = await _report(client, run_id)
        problem_id = reported["problem"]["problem_id"]
        diagnosed = await _diagnose(client, problem_id)
        assert diagnosed["plan"]["route"] == "task_repair"
        problem = diagnosed["problem"]
        assert problem["workflow_state"] == "planned"
        preview = await client.post(
            f"/api/problems/{problem_id}/route-preview", json={}, headers={"X-Actor": "owner"}
        )
        assert preview.json()["plan"]["auto_executable"] is False  # auto switch defaults off
        decided = await client.post(
            f"/api/problems/{problem_id}/decisions",
            json={
                "decision": "approve",
                "route": "task_repair",
                "target_refs": [{"kind": "task", "id": "T-01"}],
                "reason": "同基线实现修复",
                "expected_revision": problem["revision"],
            },
            headers={"X-Actor": "owner"},
        )
        assert decided.status_code == 201, decided.text
        decision = decided.json()["decision"]
        revision = decided.json()["problem"]["revision"]
        executed = await client.post(
            f"/api/problems/{problem_id}/execute",
            json={"expected_revision": revision, "idempotency_key": "exec-1", "decision_id": decision["decision_id"]},
            headers={"X-Actor": "owner"},
        )
        assert executed.status_code == 202, executed.text
        body = executed.json()
        assert "execution" in body, executed.text
        replay = await client.post(
            f"/api/problems/{problem_id}/execute",
            json={"expected_revision": revision, "idempotency_key": "exec-1", "decision_id": decision["decision_id"]},
            headers={"X-Actor": "owner"},
        )
        assert replay.status_code == 202, replay.text
        assert replay.json()["idempotent_replay"] is True
        conflict = await client.post(
            f"/api/problems/{problem_id}/execute",
            json={"expected_revision": revision + 99, "idempotency_key": "exec-1", "decision_id": decision["decision_id"]},
            headers={"X-Actor": "owner"},
        )
        assert conflict.status_code == 409
    task = app.state.workbench.runs[run_id].tasks["T-01"]
    attempt_id = task["attempt"]["attempt_id"]
    assert task["attempt"]["purpose"] == "repair"
    async with _client(app) as client:
        spoofed = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={
                "check_id": "T-01:acceptance",
                "task_code": "T-01",
                "attempt_id": attempt_id,
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "input-1",
                "integration_sha": "abc123",
                "reviewer": "bot-reviewer",
                "reviewer_kind": "independent_reviewer",
            },
            headers={"X-Bot-Id": "bot-reviewer"},
        )
        assert spoofed.status_code == 403
        verification = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={
                "check_id": "T-01:acceptance",
                "task_code": "T-01",
                "attempt_id": attempt_id,
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "input-1",
                "integration_sha": "abc123",
                "reviewer": "independent-reviewer",
                "reviewer_kind": "independent_reviewer",
            },
            headers={"X-Actor": "owner"},
        )
        assert verification.status_code == 201, verification.text
        assert verification.json()["problem"]["workflow_state"] == "resolved"
    async with app.state.workbench.db_session() as session:
        from app.workflow.rework.repository import BlockerRepository, ProblemRepository

        blockers = await BlockerRepository(session).list(run_id)
        problem = await ProblemRepository(session).list(run_id)
    assert blockers == []
    assert problem[0].workflow_state == "resolved"


@pytest.mark.asyncio
async def test_skipped_evidence_never_closes_problem(app) -> None:
    run_id = _run(app)
    async with _client(app) as client:
        problem_id = (await _report(client, run_id))["problem"]["problem_id"]
        diagnosed = await _diagnose(client, problem_id)
        problem = diagnosed["problem"]
        await client.post(
            f"/api/problems/{problem_id}/decisions",
            json={
                "decision": "approve",
                "reason": "ok",
                "expected_revision": problem["revision"],
                "target_refs": [{"kind": "task", "id": "T-01"}],
            },
            headers={"X-Actor": "owner"},
        )
        # Manually put the problem into fixing without executing for this test.
        await client.post(
            f"/api/problems/{problem_id}/execute",
            json={"expected_revision": problem["revision"] + 1, "idempotency_key": "skip-1"},
            headers={"X-Actor": "owner"},
        )
        res = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={"check_id": "T-01:acceptance", "result": "skipped", "reviewer": "bot"},
            headers={"X-Bot-Id": "bot"},
        )
        assert res.status_code == 201, res.text
        assert res.json()["problem"]["workflow_state"] != "resolved"


@pytest.mark.asyncio
async def test_bot_cannot_decide_or_execute(app) -> None:
    run_id = _run(app)
    async with _client(app) as client:
        problem_id = (await _report(client, run_id))["problem"]["problem_id"]
        diagnosed = await _diagnose(client, problem_id)
        revision = diagnosed["problem"]["revision"]
        decision = await client.post(
            f"/api/problems/{problem_id}/decisions",
            json={"decision": "approve", "reason": "x", "expected_revision": revision},
            headers={"X-Bot-Id": "reviewer"},
        )
        assert decision.status_code == 403
        execute = await client.post(
            f"/api/problems/{problem_id}/execute",
            json={"expected_revision": revision, "idempotency_key": "k"},
            headers={"X-Bot-Id": "reviewer"},
        )
        assert execute.status_code == 403


@pytest.mark.asyncio
async def test_stale_baseline_blocks_execution(app) -> None:
    run_id = _run(app)
    from app.execution.run_profile import set_approved_baseline_hashes

    set_approved_baseline_hashes(app.state.workbench.runs[run_id], {"SPEC": "old", "PLAN": "old"})
    async with _client(app) as client:
        problem_id = (await _report(client, run_id))["problem"]["problem_id"]
        diagnosed = await _diagnose(client, problem_id)
        problem = diagnosed["problem"]
        await client.post(
            f"/api/problems/{problem_id}/decisions",
            json={
                "decision": "approve",
                "reason": "ok",
                "expected_revision": problem["revision"],
                "target_refs": [{"kind": "task", "id": "T-01"}],
            },
            headers={"X-Actor": "owner"},
        )
    # Simulate a baseline change after the decision.
    run = app.state.workbench.runs[run_id]
    problem_obj = None
    async with app.state.workbench.db_session() as session:
        from app.workflow.rework.repository import ProblemRepository

        problem_obj = await ProblemRepository(session).get(problem_id)
    set_approved_baseline_hashes(run, {"SPEC": "new", "PLAN": "new"})
    async with _client(app) as client:
        res = await client.post(
            f"/api/problems/{problem_id}/execute",
            json={"expected_revision": problem_obj.revision, "idempotency_key": "stale-1"},
            headers={"X-Actor": "owner"},
        )
        assert res.status_code == 409
        assert res.json()["error_category"] == "revision_conflict"

async def _approve_and_execute(client, problem: dict, *, key: str) -> dict:
    decided = await client.post(
        f"/api/problems/{problem['problem_id']}/decisions",
        json={
            "decision": "approve",
            "reason": "ok",
            "expected_revision": problem["revision"],
            "target_refs": [{"kind": "task", "id": "T-01"}],
        },
        headers={"X-Actor": "owner"},
    )
    assert decided.status_code == 201, decided.text
    revision = decided.json()["problem"]["revision"]
    executed = await client.post(
        f"/api/problems/{problem['problem_id']}/execute",
        json={"expected_revision": revision, "idempotency_key": key},
        headers={"X-Actor": "owner"},
    )
    return {
        "status": executed.status_code,
        "body": executed.json(),
        "text": executed.text,
        "problem": decided.json()["problem"],
    }


@pytest.mark.asyncio
async def test_second_problem_blocks_first_repair_until_released(app) -> None:
    run_id = _run(app)
    async with _client(app) as client:
        p1 = (await _report(client, run_id))["problem"]
        p2body = _body() | {"signature": "sig-2", "detail": "另一个问题"}
        p2 = (
            await client.post(
                f"/api/runs/{run_id}/problems", json=p2body, headers={"X-Bot-Id": "reviewer"}
            )
        ).json()["problem"]
        d1 = (await _diagnose(client, p1["problem_id"]))["problem"]
        d2 = (await _diagnose(client, p2["problem_id"]))["problem"]
        first = await _approve_and_execute(client, d1, key="p1-exec")
        assert first["status"] == 202, first["text"]
        # P1's own blocker is bypassed by its repair lane, but P2's blocker is
        # independent and must stop P2 from starting another execution.
        second = await _approve_and_execute(client, d2, key="p2-exec")
        assert second["status"] == 409, second["text"]
        assert "blocked" in second["body"]["detail"]
        d2 = second["problem"]
    async with app.state.workbench.db_session() as session:
        from app.workflow.rework.repository import BlockerRepository

        blockers = await BlockerRepository(session).list(run_id)
    assert {item.problem_id for item in blockers} == {p1["problem_id"]}
    # Release P1 only after a real verification, then P2 may execute.
    async with _client(app) as client:
        task = app.state.workbench.runs[run_id].tasks["T-01"]
        verified = await client.post(
            f"/api/problems/{p1['problem_id']}/verifications",
            json={
                "check_id": "T-01:acceptance",
                "task_code": "T-01",
                "attempt_id": task["attempt"]["attempt_id"],
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "i1",
                "integration_sha": "sha1",
                "reviewer": "independent",
                "reviewer_kind": "independent_reviewer",
            },
            headers={"X-Actor": "owner"},
        )
        assert verified.status_code == 201, verified.text
        p2_after = await _approve_and_execute(client, d2, key="p2-exec-2")
        assert p2_after["status"] == 202, p2_after["text"]


@pytest.mark.asyncio
async def test_human_pause_blocks_repair_even_with_approval(app) -> None:
    run_id = _run(app)
    app.state.workbench.set_run_control(app.state.workbench.runs[run_id], "pause", "owner")
    async with _client(app) as client:
        problem = (await _report(client, run_id))["problem"]
        diagnosed = (await _diagnose(client, problem["problem_id"]))["problem"]
        result = await _approve_and_execute(client, diagnosed, key="paused-exec")
        assert result["status"] == 409
        assert "paused" in result["body"]["detail"]

@pytest.mark.asyncio
async def test_empty_diagnosis_body_uses_the_registered_model_role(app, monkeypatch) -> None:
    from app.schemas.rework import ArtifactRef, DiagnosisSubmit

    async def fake_call_agent(role, inputs, *, registry, gateway, **kwargs):
        assert role == "rework_diagnosis"
        assert inputs["rework_problem"]["problem_id"]
        return DiagnosisSubmit(
            candidate_kind="implementation_defect",
            violations=["F1"],
            target_candidates=[ArtifactRef(kind="task", id="T-01")],
            facts=["check failed: id missing"],
            unknowns=[],
            suggested_route="task_repair",
        )

    monkeypatch.setattr("app.agents.runtime.call_agent", fake_call_agent)
    run_id = _run(app)
    async with _client(app) as client:
        problem_id = (await _report(client, run_id))["problem"]["problem_id"]
        response = await client.post(
            f"/api/problems/{problem_id}/diagnoses",
            json={},
            headers={"X-Bot-Id": "reviewer"},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["model"]["used"] is True
        assert body["model"]["role"] == "rework_diagnosis"
        assert body["diagnosis"]["target_candidates"][0]["id"] == "T-01"
        assert body["problem"]["workflow_state"] in {"planned", "needs_decision"}


@pytest.mark.asyncio
async def test_unknown_execution_requires_explicit_reconciliation(app) -> None:
    run_id = _run(app)
    async with _client(app) as client:
        problem = (await _report(client, run_id))["problem"]
        diagnosed = await _diagnose(client, problem["problem_id"])
        revision = diagnosed["problem"]["revision"]
        decided = await client.post(
            f"/api/problems/{problem['problem_id']}/decisions",
            json={
                "decision": "approve",
                "reason": "ok",
                "expected_revision": revision,
                "target_refs": [{"kind": "task", "id": "T-01"}],
            },
            headers={"X-Actor": "owner"},
        )
        revision = decided.json()["problem"]["revision"]
        executed = await client.post(
            f"/api/problems/{problem['problem_id']}/execute",
            json={"expected_revision": revision, "idempotency_key": "unknown-exec"},
            headers={"X-Actor": "owner"},
        )
        assert executed.status_code == 202, executed.text
        execution_id = executed.json()["execution"]["execution_id"]
    # Simulate a restart after commit but before _finish_execution.
    async with app.state.workbench.db_session() as session:
        from app.workflow.rework.repository import ExecutionRepository

        executions = ExecutionRepository(session)
        execution = next(
            item for item in await executions.list(problem["problem_id"]) if item.execution_id == execution_id
        )
        execution.status = "unknown"
        execution.error = "crashed"
        await executions.update(execution)
        await session.commit()
    async with _client(app) as client:
        detail = await client.get(f"/api/problems/{problem['problem_id']}")
        revision = detail.json()["problem"]["revision"]
        denied = await client.post(
            f"/api/problems/{problem['problem_id']}/execute",
            json={"expected_revision": revision, "idempotency_key": "retry-after-unknown"},
            headers={"X-Actor": "owner"},
        )
        assert denied.status_code == 409
        verify_unknown = await client.post(
            f"/api/problems/{problem['problem_id']}/verifications",
            json={
                "check_id": "T-01:acceptance",
                "task_code": "T-01",
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "i",
                "integration_sha": "sha",
            },
            headers={"X-Actor": "owner"},
        )
        assert verify_unknown.status_code == 409
        assert "unknown" in verify_unknown.json()["detail"]
        assert "unknown" in denied.json()["detail"]
        reconciled = await client.post(
            f"/api/problems/{problem['problem_id']}/reconcile",
            json={"decision": "mark_failed", "reason": "进程在收尾前退出", "expected_revision": revision},
            headers={"X-Actor": "owner"},
        )
        assert reconciled.status_code == 200, reconciled.text
        assert reconciled.json()["execution"]["status"] == "failed"
        assert reconciled.json()["problem"]["workflow_state"] == "planned"


@pytest.mark.asyncio
async def test_source_point_reverify_breaks_the_self_lock(app) -> None:
    bench = app.state.workbench
    project = bench.create_project("source-target")
    run = bench.create_run(project["id"], "idea")
    cards = [dict(_card("T-01").model_dump()), dict(_card("T-02").model_dump())]
    cards[1]["depends_on"] = ["T-01"]
    run.artifacts["plan"] = TaskGraph.model_validate({"tasks": cards}).model_dump()
    bench._materialize_tasks(run)
    for code in ("T-01", "T-02"):
        run.tasks[code]["state"] = "done"
        run.tasks[code]["evidence"] = [{"kind": "command", "summary": "ok", "path": EVIDENCE}]
    async with _client(app) as client:
        created = await client.post(
            f"/api/runs/{run.id}/problems",
            json={
                "kind": "implementation_defect",
                "detail": "T-02 集成检查发现 T-01 接口字段错误",
                "task_code": "T-02",
                "source_refs": [
                    {"kind": "task", "id": "T-02"},
                    {"kind": "check", "id": "T-02:0"},
                ],
                "evidence_refs": [EVIDENCE],
                "signature": "source-target-sig",
            },
            headers={"X-Bot-Id": "reviewer"},
        )
        problem_id = created.json()["problem"]["problem_id"]
        diagnosed = await client.post(
            f"/api/problems/{problem_id}/diagnoses",
            json={
                "candidate_kind": "implementation_defect",
                "target_candidates": [{"kind": "task", "id": "T-01"}],
                "facts": ["T-02 integration check says T-01 returns wrong field"],
            },
            headers={"X-Bot-Id": "reviewer"},
        )
        revision = diagnosed.json()["problem"]["revision"]
        decided = await client.post(
            f"/api/problems/{problem_id}/decisions",
            json={
                "decision": "approve",
                "reason": "source/target are different",
                "expected_revision": revision,
                "target_refs": [{"kind": "task", "id": "T-01"}],
            },
            headers={"X-Actor": "owner"},
        )
        executed = await client.post(
            f"/api/problems/{problem_id}/execute",
            json={"expected_revision": decided.json()["problem"]["revision"], "idempotency_key": "st-exec"},
            headers={"X-Actor": "owner"},
        )
        assert executed.status_code == 202, executed.text
        execution_id = executed.json()["execution"]["execution_id"]
        assert run.tasks["T-02"]["state"] in {"blocked", "stale"}
        bench.rework_blockers.setdefault(run.id, {}).setdefault("", {})["human:owner"] = "人工暂停"
        paused = await client.post(
            f"/api/problems/{problem_id}/reverify",
            json={"task_code": "T-02", "reason": "人工暂停期间不得执行"},
            headers={"X-Actor": "owner"},
        )
        assert paused.status_code == 409, paused.text
        bench.rework_blockers[run.id][""].pop("human:owner")
        bench.rework_blockers.setdefault(run.id, {}).setdefault("T-02", {})["P-other"] = "rework"
        other_blocked = await client.post(
            f"/api/problems/{problem_id}/reverify",
            json={"task_code": "T-02", "reason": "其他问题阻塞"},
            headers={"X-Actor": "owner"},
        )
        assert other_blocked.status_code == 409, other_blocked.text
        bench.rework_blockers[run.id]["T-02"].pop("P-other")
        reverified = await client.post(
            f"/api/problems/{problem_id}/reverify",
            json={"task_code": "T-02", "reason": "原发现点复验"},
            headers={"X-Actor": "owner"},
        )
        assert reverified.status_code == 202, reverified.text
        source_attempt = reverified.json()["attempt_id"]
        assert source_attempt
        assert run.tasks["T-02"]["state"] == "done"
        assert run.tasks["T-02"]["attempt"]["purpose"] == "reverify"
        # The problem owns the blocker until verification accepts the evidence;
        # finishing the source attempt must not silently release it.
        assert problem_id in bench.rework_blockers[run.id]["T-02"]
        target_attempt = run.tasks["T-01"]["attempt"]["attempt_id"]
        unbound = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={
                "check_id": "T-02:acceptance",
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "unbound-input",
                "integration_sha": "unbound-sha",
                "reviewer": "independent-reviewer",
                "reviewer_kind": "independent_reviewer",
            },
            headers={"X-Actor": "owner"},
        )
        assert unbound.status_code == 422, unbound.text
        mismatched = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={
                "check_id": "T-02:acceptance",
                "task_code": "T-01",
                "attempt_id": target_attempt,
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "mismatched-input",
                "integration_sha": "mismatched-sha",
                "reviewer": "independent-reviewer",
                "reviewer_kind": "independent_reviewer",
            },
            headers={"X-Actor": "owner"},
        )
        assert mismatched.status_code == 422, mismatched.text
        run.tasks["T-02"]["assignment"] = {"assignee_bot_id": "reviewer"}
        self_review = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={
                "check_id": "T-02:acceptance",
                "task_code": "T-02",
                "attempt_id": source_attempt,
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "self-review-input",
                "integration_sha": "self-review-sha",
            },
            headers={"X-Bot-Id": "reviewer"},
        )
        assert self_review.status_code == 403, self_review.text
        run.approved_baseline_hashes["PLAN"] = "new-plan"
        run.tasks["T-02"]["attempt"]["baseline_hashes"] = {"PLAN": "old-plan"}
        stale_attempt = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={
                "check_id": "T-02:acceptance",
                "task_code": "T-02",
                "attempt_id": source_attempt,
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "stale-baseline-input",
                "integration_sha": "stale-baseline-sha",
            },
            headers={"X-Actor": "owner"},
        )
        assert stale_attempt.status_code == 409, stale_attempt.text
        run.approved_baseline_hashes.pop("PLAN", None)
        run.tasks["T-02"]["attempt"]["baseline_hashes"] = {}
        run.tasks["T-02"]["attempt"]["rework_reverify_execution_id"] = "old-execution"
        stale_reverify = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={
                "check_id": "T-02:acceptance",
                "task_code": "T-02",
                "attempt_id": source_attempt,
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "stale-reverify-input",
                "integration_sha": "stale-reverify-sha",
            },
            headers={"X-Actor": "owner"},
        )
        assert stale_reverify.status_code == 422, stale_reverify.text
        run.tasks["T-02"]["attempt"]["rework_reverify_execution_id"] = execution_id
        first = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={
                "check_id": "T-01:acceptance",
                "task_code": "T-01",
                "attempt_id": target_attempt,
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "target-input",
                "integration_sha": "target-sha",
                "reviewer": "independent-reviewer",
                "reviewer_kind": "independent_reviewer",
            },
            headers={"X-Actor": "owner"},
        )
        assert first.status_code == 201, first.text
        assert first.json()["problem"]["workflow_state"] == "reverifying"
        second = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={
                "check_id": "T-02:acceptance",
                "task_code": "T-02",
                "attempt_id": source_attempt,
                "evidence_refs": [EVIDENCE],
                "result": "passed",
                "input_fingerprint": "source-input",
                "integration_sha": "source-sha",
                "reviewer": "independent-reviewer",
                "reviewer_kind": "independent_reviewer",
            },
            headers={"X-Actor": "owner"},
        )
        assert second.status_code == 201, second.text
        assert second.json()["problem"]["workflow_state"] == "resolved"
        assert problem_id not in bench.rework_blockers.get(run.id, {}).get("T-02", {})
