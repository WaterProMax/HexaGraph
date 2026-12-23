from __future__ import annotations

from unittest.mock import AsyncMock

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


def _card() -> TaskCard:
    return TaskCard.model_validate({
        "code": "T-01", "title": "T-01", "kind": "impl", "module": "M1",
        "sources": ["F1"], "description": "d", "write_set": ["src/t01.py"],
        "outputs": ["src/t01.py"], "depends_on": [], "points": 2, "priority": "P0",
        "role": "coder",
        "acceptance": [AcceptanceCheck(
            cmd=["python", "-m", "pytest", "tests/test_t01.py", "-q"],
            pass_criteria="ok", from_criterion="F1",
        )],
        "budget": Budget(),
    })


@pytest.fixture
async def app(tmp_path):
    app = create_app()
    app.state.workbench = Workbench(
        Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), tmp_path,
        execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True),
    )
    await app.state.workbench._ensure_db()
    try:
        yield app
    finally:
        await app.state.workbench.close()


def _client(app):
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


def _run(app, *, enabled: bool) -> str:
    bench = app.state.workbench
    project = bench.create_project("review-api")
    run = bench.create_run(project["id"], "idea", review_repair_enabled=enabled)
    run.artifacts["plan"] = TaskGraph(tasks=[_card()]).model_dump()
    bench._materialize_tasks(run)
    task = run.tasks["T-01"]
    task["state"] = "done"
    task["evidence"] = [{"kind": "command", "summary": "ok", "path": EVIDENCE}]
    task["review_ledger"] = {
        "schema_version": 1, "task_code": "T-01", "last_review_round": 1,
        "findings": [{
            "finding_id": "fnd-pending-1", "status": "open",
            "disposition": "trusted_semantic_defect", "verification_status": "verified",
            "blocking": True, "kind": "缺陷", "text": "非对象 JSON 必须返回 400 JSON",
            "contract_ref": "F1", "relative_path": "app/server.py",
            "expected": "400 JSON", "actual": "500 HTML",
            "evidence_items": [], "evidence_refs": [], "history": [],
        }],
    }
    return run.id


async def _report(client, run_id: str) -> dict:
    res = await client.post(f"/api/runs/{run_id}/problems", json={
        "kind": "implementation_defect", "title": "接口缺陷", "detail": "实现与 F1 不一致",
        "severity": "blocker", "task_code": "T-01",
        "source_refs": [{"kind": "task", "id": "T-01"}], "evidence_refs": [EVIDENCE],
        "signature": "sig-1",
    }, headers={"X-Bot-Id": "reviewer"})
    assert res.status_code == 201, res.text
    return res.json()


async def _planned(client, problem_id: str) -> dict:
    res = await client.post(f"/api/problems/{problem_id}/diagnoses", json={
        "candidate_kind": "implementation_defect", "violations": ["F1"],
        "target_candidates": [{"kind": "task", "id": "T-01"}],
        "facts": ["integration check failed"], "bot_id": "reviewer",
        "model_ref": "bot:reviewer",
    }, headers={"X-Bot-Id": "reviewer"})
    assert res.status_code == 201, res.text
    return res.json()["problem"]


@pytest.mark.asyncio
async def test_create_run_policy_flag_default_off_and_explicit_enable(app, monkeypatch):
    bench = app.state.workbench
    bench.start_idea = AsyncMock(return_value={"stopped": "design"})
    project = bench.create_project("policy-api")
    async with _client(app) as client:
        old = await client.post(f"/api/projects/{project['id']}/runs", json={"idea": "old"})
        assert old.status_code == 200, old.text
        old_run = bench.runs[old.json()["run"]["id"]]
        assert old_run.artifacts["review_repair_policy"]["enabled"] is False
        new = await client.post(
            f"/api/projects/{project['id']}/runs",
            json={"idea": "new", "review_repair_enabled": True},
        )
        assert new.status_code == 200, new.text
        new_run = bench.runs[new.json()["run"]["id"]]
        assert new_run.artifacts["review_repair_policy"]["enabled"] is True
        assert new_run.artifacts["review_repair_policy"]["bound_run_id"] == new_run.id


@pytest.mark.asyncio
async def test_pending_findings_and_explicit_adjudication_audit(app):
    run_id = _run(app, enabled=True)
    async with _client(app) as client:
        reported = await _report(client, run_id)
        problem_id = reported["problem"]["problem_id"]
        problem = await _planned(client, problem_id)
        detail = await client.get(f"/api/problems/{problem_id}")
        assert detail.status_code == 200, detail.text
        pending = detail.json()["pending_findings"]
        assert [item["finding_id"] for item in pending] == ["fnd-pending-1"]
        res = await client.post(
            f"/api/problems/{problem_id}/decisions",
            json={
                "decision": "defer", "reason": "先保留失败证据",
                "expected_revision": problem["revision"],
                "finding_adjudications": [{
                    "finding_id": "fnd-pending-1", "action": "dismiss",
                    "reason": "人工核实为误报", "evidence_items": [],
                }],
            },
            headers={"X-Actor": "owner"},
        )
        assert res.status_code == 201, res.text
        decision = res.json()["decision"]
        assert decision["finding_adjudications"][0]["finding_id"] == "fnd-pending-1"
        assert decision["finding_adjudications"][0]["reason"] == "人工核实为误报"
        task = app.state.workbench.runs[run_id].tasks["T-01"]
        finding = next(f for f in task["review_ledger"]["findings"] if f["finding_id"] == "fnd-pending-1")
        assert finding["status"] == "dismissed"
        assert finding["resolution"] != "verified"


@pytest.mark.asyncio
async def test_finding_adjudication_rejected_when_policy_disabled_or_invalid(app):
    run_id = _run(app, enabled=False)
    async with _client(app) as client:
        reported = await _report(client, run_id)
        problem_id = reported["problem"]["problem_id"]
        problem = await _planned(client, problem_id)
        res = await client.post(
            f"/api/problems/{problem_id}/decisions",
            json={
                "decision": "defer", "reason": "x",
                "expected_revision": problem["revision"],
                "finding_adjudications": [{
                    "finding_id": "fnd-pending-1", "action": "retry",
                    "reason": "保持 open", "evidence_items": [],
                }],
            },
            headers={"X-Actor": "owner"},
        )
        assert res.status_code in {400, 409}, res.text
        task = app.state.workbench.runs[run_id].tasks["T-01"]
        assert task["review_ledger"]["findings"][0]["status"] == "open"
