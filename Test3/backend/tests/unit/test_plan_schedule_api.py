"""Read-only GET /runs/{id}/plan-schedule: current plan CPM, never cancelled history."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.docs.checks import critical_path
from app.main import create_app
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import TaskCard, TaskGraph


def _card(code: str, **kwargs) -> TaskCard:
    return TaskCard.model_validate(
        {
            "code": code,
            "title": kwargs.get("title", code),
            "kind": kwargs.get("kind", "impl"),
            "module": "M1",
            "sources": ["F1"],
            "description": "d",
            "write_set": [f"src/{code}.py"],
            "outputs": [f"src/{code}.py"],
            "acceptance": [AcceptanceCheck(cmd=["pytest"], pass_criteria="ok", from_criterion="F1")],
            "depends_on": kwargs.get("depends_on", []),
            "points": kwargs.get("points", 3),
            "priority": kwargs.get("priority", "P0"),
            "role": kwargs.get("role", "coder"),
            "budget": Budget(),
        }
    )


def _diamond() -> TaskGraph:
    return TaskGraph(
        tasks=[
            _card("T-01", points=2, title="start"),
            _card("T-02", points=5, depends_on=["T-01"], title="long"),
            _card("T-03", points=1, depends_on=["T-01"], title="short"),
            _card("T-04", points=2, depends_on=["T-02", "T-03"], title="join"),
        ]
    )


def _runtime_task(code: str, state: str) -> dict:
    return {"id": f"run-1:{code}", "code": code, "state": state, "revision": 1, "card": {"code": code}}


def _workbench(*, plan: dict | None, extra_tasks: dict | None = None):
    artifacts = {} if plan is None else {"plan": plan}
    tasks = extra_tasks or {}
    run = SimpleNamespace(id="run-1", project_id="p-1", artifacts=artifacts, tasks=tasks)
    return SimpleNamespace(runs={"run-1": run})


@pytest.fixture
def app():
    application = create_app()
    application.state.workbench = _workbench(plan=None)
    return application


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


@pytest.mark.asyncio
async def test_plan_schedule_returns_current_plan_cpm(app) -> None:
    graph = _diamond()
    app.state.workbench = _workbench(
        plan=graph.model_dump(),
        extra_tasks={
            "T-01": _runtime_task("T-01", "done"),
            "T-OLD": _runtime_task("T-OLD", "cancelled"),
        },
    )
    async with _client(app) as client:
        response = await client.get("/api/runs/run-1/plan-schedule")
    assert response.status_code == 200
    payload = response.json()
    assert payload["span"] == 9
    assert payload["unit"] == "points"
    assert payload["critical_path"] == critical_path(graph)
    assert payload["critical_path"] == ["T-01", "T-02", "T-04"]
    codes = [row["code"] for row in payload["tasks"]]
    assert codes == ["T-01", "T-02", "T-03", "T-04"]
    assert "T-OLD" not in codes
    by_code = {row["code"]: row for row in payload["tasks"]}
    assert by_code["T-01"]["es"] == 0
    assert by_code["T-02"]["es"] == 2
    assert by_code["T-03"]["es"] == 2
    assert by_code["T-04"]["es"] == 7
    assert by_code["T-04"]["ef"] == 9
    assert by_code["T-03"]["slack"] == 4
    assert by_code["T-03"]["on_critical_path"] is False
    assert by_code["T-02"]["on_critical_path"] is True
    assert by_code["T-01"]["title"] == "start"
    assert by_code["T-02"]["points"] == 5


@pytest.mark.asyncio
async def test_plan_schedule_missing_plan_is_empty_200(app) -> None:
    app.state.workbench = _workbench(plan=None, extra_tasks={"T-OLD": _runtime_task("T-OLD", "cancelled")})
    async with _client(app) as client:
        response = await client.get("/api/runs/run-1/plan-schedule")
    assert response.status_code == 200
    assert response.json() == {"span": 0, "unit": "points", "critical_path": [], "tasks": []}


@pytest.mark.asyncio
async def test_plan_schedule_empty_tasks_is_empty_200(app) -> None:
    app.state.workbench = _workbench(plan={"tasks": []})
    async with _client(app) as client:
        response = await client.get("/api/runs/run-1/plan-schedule")
    assert response.status_code == 200
    assert response.json() == {"span": 0, "unit": "points", "critical_path": [], "tasks": []}


@pytest.mark.asyncio
async def test_plan_schedule_unknown_run_is_404(app) -> None:
    async with _client(app) as client:
        response = await client.get("/api/runs/missing/plan-schedule")
    assert response.status_code == 404
