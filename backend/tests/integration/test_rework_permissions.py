from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.bots.registry import BotRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.projects.membership import MembershipCreate, MembershipService
from app.schemas.bot import BotCreate
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles


@pytest.fixture
async def app(tmp_path: Path):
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


async def _run(app) -> tuple[str, str, str]:
    bench = app.state.workbench
    project = bench.create_project("permissions")
    run = bench.create_run(project["id"], "idea")
    card = TaskCard.model_validate({
        "code": "T-01", "title": "T", "kind": "impl", "module": "M1", "sources": ["F1"],
        "description": "d", "write_set": ["src/t.py"], "outputs": ["src/t.py"],
        "acceptance": [AcceptanceCheck(cmd=["python", "-m", "pytest", "-q"], pass_criteria="ok", from_criterion="F1")],
        "depends_on": [], "points": 2, "priority": "P0", "role": "coder", "budget": Budget(),
    })
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    bench._materialize_tasks(run)
    async with bench.db_session() as session:
        member = await BotRegistry(session).create(BotCreate(
            display_name="Member", role_template="developer", provider_ref="dashscope",
            model="m", slot="coder", secret_ref="DASHSCOPE_API_KEY",
        ))
        outsider = await BotRegistry(session).create(BotCreate(
            display_name="Outsider", role_template="developer", provider_ref="dashscope",
            model="m", slot="coder", secret_ref="DASHSCOPE_API_KEY",
        ))
        await MembershipService(session).add(
            project["id"], MembershipCreate(bot_id=member.bot_id, role_in_project="coder", is_leader=True)
        )
        await session.commit()
    return run.id, member.bot_id, outsider.bot_id


def _body() -> dict:
    return {
        "kind": "implementation_defect",
        "detail": "x",
        "task_code": "T-01",
        "source_refs": [{"kind": "task", "id": "T-01"}],
        "signature": "sig",
    }


@pytest.mark.asyncio
async def test_non_member_bot_cannot_report_problem(app) -> None:
    run_id, member, outsider = await _run(app)
    async with _client(app) as client:
        denied = await client.post(
            f"/api/runs/{run_id}/problems", json=_body(), headers={"X-Bot-Id": outsider}
        )
        assert denied.status_code == 403
        assert denied.json()["error_category"] == "forbidden"
        accepted = await client.post(
            f"/api/runs/{run_id}/problems", json=_body(), headers={"X-Bot-Id": member}
        )
        assert accepted.status_code == 201, accepted.text


@pytest.mark.asyncio
async def test_human_owner_can_report_without_bot_membership(app) -> None:
    run_id, _, _ = await _run(app)
    async with _client(app) as client:
        accepted = await client.post(
            f"/api/runs/{run_id}/problems", json=_body(), headers={"X-Actor": "owner"}
        )
    assert accepted.status_code == 201


@pytest.mark.asyncio
async def test_non_member_bot_cannot_submit_diagnosis_or_verification(app) -> None:
    run_id, member, outsider = await _run(app)
    async with _client(app) as client:
        created = await client.post(
            f"/api/runs/{run_id}/problems", json=_body(), headers={"X-Bot-Id": member}
        )
        problem_id = created.json()["problem"]["problem_id"]
        diagnosis = await client.post(
            f"/api/problems/{problem_id}/diagnoses",
            json={
                "candidate_kind": "implementation_defect",
                "target_candidates": [{"kind": "task", "id": "T-01"}],
                "facts": ["x"],
            },
            headers={"X-Bot-Id": outsider},
        )
        assert diagnosis.status_code == 403
        verification = await client.post(
            f"/api/problems/{problem_id}/verifications",
            json={"check_id": "T-01:acceptance", "result": "skipped", "reviewer": "outsider"},
            headers={"X-Bot-Id": outsider},
        )
        assert verification.status_code == 403

@pytest.mark.asyncio
async def test_bot_member_with_wrong_role_cannot_diagnose(app) -> None:
    run_id, member, _ = await _run(app)
    async with _client(app) as client:
        created = await client.post(
            f"/api/runs/{run_id}/problems", json=_body(), headers={"X-Bot-Id": member}
        )
        problem_id = created.json()["problem"]["problem_id"]
        denied = await client.post(
            f"/api/problems/{problem_id}/diagnoses",
            json={
                "candidate_kind": "design_gap",
                "target_candidates": [{"kind": "task", "id": "T-01"}],
                "facts": ["design missing"],
            },
            headers={"X-Bot-Id": member},
        )
        assert denied.status_code == 403
        assert "required role" in denied.json()["detail"]
