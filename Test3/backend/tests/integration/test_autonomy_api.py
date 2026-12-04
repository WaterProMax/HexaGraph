from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import load_models, load_roles


def _app(tmp_path):
    app = create_app()
    app.state.workbench = Workbench(Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), tmp_path)
    return app


async def _wait_pending(bench: Workbench, run_id: str):
    for _ in range(50):
        pending = bench.permissions.pending(run_id)
        if pending:
            return pending[0]
        await asyncio.sleep(0.01)
    raise AssertionError("pending permission did not appear")


@pytest.mark.asyncio
async def test_autonomy_defaults_and_full_requires_confirmation(tmp_path) -> None:
    app = _app(tmp_path)
    bench = app.state.workbench
    project = bench.create_project("perms")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        path = f"/api/projects/{project['id']}/autonomy"
        assert (await client.get(path)).json()["mode"] == "confirm"
        denied = await client.put(path, json={"mode": "full"})
        assert denied.status_code == 403
        assert "需要明确确认" in denied.text
        assert (await client.put(path, json={"mode": "full", "confirm_full": True})).status_code == 200
        assert (await client.get(path)).json()["mode"] == "full"
        assert (await client.put(path, json={"mode": "confirm"})).status_code == 200
        assert (await client.get(path)).json()["mode"] == "confirm"
        evil = await client.put(path, json={"mode": "confirm"}, headers={"Origin": "https://evil.example"})
        assert evil.status_code == 403
        assert (await client.put(path, json={"mode": "yolo"})).status_code == 422
        assert (await client.get("/api/projects/missing/autonomy")).status_code == 404
    await bench.close()


@pytest.mark.asyncio
async def test_autonomy_mode_survives_workbench_restart(tmp_path) -> None:
    app = _app(tmp_path)
    bench = app.state.workbench
    project = bench.create_project("perms")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        response = await client.put(
            f"/api/projects/{project['id']}/autonomy",
            json={"mode": "full", "confirm_full": True},
        )
        assert response.status_code == 200
    await bench.close()
    restarted = _app(tmp_path)
    async with AsyncClient(transport=ASGITransport(app=restarted), base_url="http://127.0.0.1") as client:
        body = (await client.get(f"/api/projects/{project['id']}/autonomy")).json()
    assert body["mode"] == "full"
    await restarted.state.workbench.close()


@pytest.mark.asyncio
async def test_resolve_unknown_is_404_and_repeat_is_409(tmp_path) -> None:
    app = _app(tmp_path)
    bench = app.state.workbench
    project = bench.create_project("perms")
    run = bench.create_run(project["id"], "idea")
    waiting = asyncio.create_task(
        bench.permissions.request(run.id, "T-01", ["npm", "install"], "安装项目依赖", "B")
    )
    item = await _wait_pending(bench, run.id)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        missing = await client.post(
            f"/api/runs/{run.id}/permissions/missing/resolve",
            json={"decision": "deny"},
        )
        assert missing.status_code == 404
        listed = await client.get(f"/api/runs/{run.id}/permissions")
        assert listed.status_code == 200
        assert listed.json()["items"][0]["id"] == item.id
        ok = await client.post(
            f"/api/runs/{run.id}/permissions/{item.id}/resolve",
            json={"decision": "allow_once"},
        )
        assert ok.status_code == 200
        again = await client.post(
            f"/api/runs/{run.id}/permissions/{item.id}/resolve",
            json={"decision": "deny"},
        )
        assert again.status_code == 409
        assert (await client.get("/api/runs/missing/permissions")).status_code == 404
    assert await waiting == "allowed"
    await bench.close()
