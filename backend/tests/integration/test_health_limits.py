from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import load_limits, load_models, load_roles


@pytest.mark.asyncio
async def test_health_limits_reads_load_limits_at_request_time(tmp_path, monkeypatch) -> None:
    app = create_app()
    app.state.workbench = Workbench(
        Gateway(load_models(), ScriptedProvider()),
        RoleRegistry(load_roles()),
        tmp_path,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/api/health/limits")
        assert res.status_code == 200
        limits = load_limits()
        assert res.json() == {
            "concurrency": limits["orchestrator"]["concurrency"],
            "max_repair_rounds": limits["orchestrator"]["max_repair_rounds"],
            "tokens_per_point": limits["orchestrator"]["tokens_per_point"],
            "p1_pass_ratio": limits["acceptance"]["p1_pass_ratio"],
        }

        monkeypatch.setattr(
            "app.api.routes.load_limits",
            lambda: {
                "orchestrator": {
                    "concurrency": 99,
                    "max_repair_rounds": 11,
                    "tokens_per_point": 3,
                },
                "acceptance": {"p1_pass_ratio": 0.12},
            },
        )
        patched = await client.get("/api/health/limits")
        assert patched.status_code == 200
        assert patched.json() == {
            "concurrency": 99,
            "max_repair_rounds": 11,
            "tokens_per_point": 3,
            "p1_pass_ratio": 0.12,
        }
