"""Role scheduling through real files, Git integration and a running Node service."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx

from app.agents.runtime import RoleRegistry
from app.bots.registry import BotRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.projects.membership import MembershipCreate, MembershipService
from app.schemas.bot import BotCreate
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.completion import verify_task_completion
from app.workspace.projects import checked_git


async def test_auto_dispatch_generates_accepts_integrates_and_runs(tmp_path: Path) -> None:
    files = {
        "package.json": json.dumps({
            "name": "dispatch-e2e", "version": "1.0.0",
            "scripts": {"dev": "node server.js", "test": "node --test server.test.js"},
        }),
        "server.js": (
            "const http = require('node:http');\n"
            "function app() { return http.createServer((req, res) => {\n"
            "  res.setHeader('content-type', 'application/json');\n"
            "  res.end(JSON.stringify({status: 'ok'}));\n"
            "}); }\n"
            "module.exports = app;\n"
            "if (require.main === module) app().listen(Number(process.env.PORT), process.env.HOST);\n"
        ),
        "server.test.js": (
            "const {test} = require('node:test');\n"
            "const assert = require('node:assert/strict');\n"
            "const app = require('./server');\n"
            "test('serves application response', async () => {\n"
            "  const server = app();\n"
            "  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));\n"
            "  try {\n"
            "    const response = await fetch('http://127.0.0.1:' + server.address().port);\n"
            "    assert.equal(response.status, 200);\n"
            "    assert.deepEqual(await response.json(), {status: 'ok'});\n"
            "  } finally { server.closeAllConnections(); await new Promise(resolve => server.close(resolve)); }\n"
            "});\n"
        ),
    }
    provider = ScriptedProvider([
        {"tool_calls": [
            {"name": "write_file", "arguments": {"path": path, "content": content}}
            for path, content in files.items()
        ]},
        {"done": True, "summary": "HTTP application and behavioral test", "files": list(files)},
        {"verdict": "pass", "issues": []},
    ])
    bench = Workbench(
        Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path / "data",
        projects_root=tmp_path / "frontend/projects", project_auto_push=False,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
    )
    try:
        selected = tmp_path / "user-selected" / "Projects"
        project = bench.create_project("Dispatch E2E", storage_directory=str(selected))
        root = Path(project["directory"])
        assert root.parent == selected
        assert root.parent != bench.projects_root
        run = bench.create_run(project["id"], "Create an HTTP application")
        run.engine.current = "7"
        async with bench.db_session() as session:
            bot = await BotRegistry(session).create(BotCreate(
                display_name="Developer", role_template="developer", provider_ref="dashscope",
                model="qwen-plus", slot="coder", secret_ref="DASHSCOPE_API_KEY",
            ))
            await MembershipService(session).add(
                project["id"], MembershipCreate(bot_id=bot.bot_id, role_in_project="coder", is_leader=True),
            )
            await session.commit()
        card = TaskCard(
            code="T01", title="HTTP service", kind="impl", module="M1", sources=["F1"],
            description="Create an HTTP service and exercise its actual response.",
            write_set=list(files), outputs=list(files), depends_on=[], points=2, priority="P0", role="coder",
            acceptance=[AcceptanceCheck(
                cmd=["npm", "test"], pass_criteria="HTTP response passes", from_criterion="F1",
            )],
        )
        run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
        bench._materialize_tasks(run)
        assert await bench.schedule_once(run) == ["T01"]
        task = run.tasks["T01"]
        assert task["state"] == "done", task.get("last_error")
        assert task["assignment"]["assignee_bot_id"] == bot.bot_id
        assert task["assignment"]["source"] == "auto"
        assert task["attempt"]["status"] == "finished_ok"
        assert {item["kind"] for item in task["evidence"]} >= {"command", "review", "merge"}
        assert all((root / path).read_text(encoding="utf-8") == content for path, content in files.items())
        assert task["attempt"]["commit"] in checked_git(root, "rev-list", "HEAD").splitlines()
        proof = verify_task_completion(run, task, task["attempt"], expected_repo=bench.run_directory(run) / "repo")
        assert proof.ok, proof.as_dict()
        assigned = next(event for event in run.events if event["kind"] == "task.assigned")
        running = next(event for event in run.events if event["kind"] == "task.state_changed" and event["payload"]["to"] == "running")
        assert run.events.index(assigned) < run.events.index(running)

        provider.push({
            "languages": ["JavaScript"], "summary": "Node HTTP application", "blockers": [],
            "config": {"services": [{"name": "web", "runtime": "node", "script": "dev"}]},
        })
        state = await bench.project_local_status(project["id"])
        await bench.start_project_local(project["id"], state["config_hash"], state["source_hash"])
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = await bench.project_local_status(project["id"])
            if state["status"] in {"running", "failed"}:
                break
            await asyncio.sleep(.05)
        assert state["status"] == "running", state
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(state["services"][0]["url"])
            assert response.status_code == 200 and response.json() == {"status": "ok"}
        await bench.stop_project_local(project["id"])
        assert (await bench.project_local_status(project["id"]))["status"] == "stopped"
        assert not bench.local_runner.sessions[project["id"]].processes
    finally:
        await bench.close()
