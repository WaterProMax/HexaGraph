"""Natural-language product iteration reuses the local automation driver."""

from __future__ import annotations

from pathlib import Path

import httpx
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from tests.e2e.test_project_automation import FILES, body, finish, setup


async def test_iterate_merges_feedback_and_restarts_preview(tmp_path: Path) -> None:
    bench, run, project, gate, provider = await setup(tmp_path)
    app = create_app()
    app.state.workbench = bench
    welcome = "/* welcome */\n" + FILES["server.js"]
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            started = await client.post(f"/api/runs/{run.id}/automation/start", json=body(run, gate))
            assert started.status_code == 200, started.text
            state = await finish(bench, run)
            assert state["status"] == "completed", state
            empty = await client.post(
                f"/api/runs/{run.id}/iterate",
                json={"feedback": "   ", "confirm_local_execution": True},
            )
            assert empty.status_code == 422
            denied = await client.post(
                f"/api/runs/{run.id}/iterate",
                json={"feedback": "首页加上一句欢迎", "confirm_local_execution": False},
            )
            assert denied.status_code == 403
            provider.queue.extend([
                {"tasks": [{
                    "code": "NEW",
                    "title": "欢迎语",
                    "kind": "impl",
                    "module": "M1",
                    "sources": ["F1"],
                    "description": "在服务响应文件里留下欢迎标记",
                    "write_set": ["server.js"],
                    "outputs": ["server.js"],
                    "acceptance": [{
                        "cmd": ["npm", "test"],
                        "pass_criteria": "tests pass",
                        "from_criterion": "F1",
                    }],
                    "depends_on": [],
                    "points": 1,
                    "priority": "P0",
                    "role": "coder",
                }]},
                {"tool_calls": [{"name": "write_file", "arguments": {"path": "server.js", "content": welcome}}]},
                {"done": True, "summary": "欢迎语已写入", "files": ["server.js"]},
                {"verdict": "pass", "issues": []},
                {"languages": ["JavaScript"], "summary": "Node HTTP application", "blockers": [],
                 "config": {"services": [{"name": "web", "runtime": "node", "script": "dev"}]}},
            ])
            response = await client.post(
                f"/api/runs/{run.id}/iterate",
                json={"feedback": "首页加上一句欢迎", "confirm_local_execution": True},
            )
            assert response.status_code == 200, response.text
            assert response.json()["task_codes"] == ["ITR-01"]
            state = await finish(bench, run)
            assert state["status"] == "completed", (state, run.tasks.get("ITR-01"))
            assert run.tasks["ITR-01"]["state"] == "done"
            assert run.tasks["T01"]["state"] == "done"
            written = (Path(project["directory"]) / "server.js").read_text(encoding="utf-8")
            assert written.startswith("/* welcome */")
            assert "automation-ok" in written
            assert any(event["kind"] == "automation.iteration_started" for event in run.events)
            approved = [item for item in run.gates if item["kind"] == "验收确认" and item["status"] == "approved"]
            assert approved
            async with httpx.AsyncClient(trust_env=False) as http:
                page = await http.get(state["services"][0]["url"])
            assert page.status_code == 200 and page.text == "automation-ok"
    finally:
        await bench.close()
