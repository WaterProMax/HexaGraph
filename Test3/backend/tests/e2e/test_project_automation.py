"""One local approval drives real Git, task commands, acceptance and HTTP startup."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.bots.registry import BotRegistry
from app.execution.authorization import decide_execution
from app.execution.baseline import hash_artifact
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.projects.membership import MembershipCreate, MembershipService
from app.schemas.bot import BotCreate
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import SpecDoc, SpecItem, TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workspace.projects import checked_git

FILES = {
    "package.json": json.dumps({
        "name": "automation-e2e", "version": "1.0.0",
        "scripts": {"dev": "node server.js", "test": "node --test server.test.js"},
        "dependencies": {"local-check": "file:./packages/local-check"},
    }),
    "server.js": (
        "require('node:http').createServer((req, res) => { res.end('automation-ok'); })"
        ".listen(Number(process.env.PORT), process.env.HOST);\n"
    ),
    "server.test.js": (
        "const {test} = require('node:test');\n"
        "const assert = require('node:assert/strict');\n"
        "test('application output', () => { assert.equal(require('local-check')(), true);"
        " assert.match(require('node:fs').readFileSync('server.js','utf8'), /automation-ok/); });\n"
    ),
    "packages/local-check/package.json": '{"name":"local-check","version":"1.0.0","main":"index.js"}\n',
    "packages/local-check/index.js": "module.exports = () => true;\n",
}


class RecordingProvider(ScriptedProvider):
    def __init__(self, queue):
        super().__init__(queue)
        self.calls = []
        self.environment_queue = []

    async def complete(self, slot, messages, **kwargs):
        self.calls.append({"slot": slot, **kwargs})
        if kwargs.get("role") == "environment_planner" and kwargs.get("tools"):
            if self.environment_queue:
                item = self.environment_queue.pop(0)
            elif messages[-1]["role"] == "tool":
                output = json.loads(messages[-1]["content"])
                item = {"done": output.get("ok", False), "summary": output.get("error", "Environment verified")}
            else:
                item = {"tool_calls": [{"name": "prepare_environment", "arguments": {}}]}
            for call in item.get("tool_calls", []):
                if call["name"] == "prepare_environment" and not call["arguments"]:
                    material = next(message["content"] for message in messages if message["role"] == "user")
                    evidence = json.loads(material.split('<资料 name="project_environment">\n', 1)[1].split("\n</资料>", 1)[0])
                    call["arguments"] = {"configuration": {
                        "languages": [], "summary": "Source and approved task language analysis",
                        "targets": [
                            {key: hint[key] for key in ("runtime", "cwd", "purpose")}
                            for hint in evidence["target_evidence"]
                        ],
                    }}
            return await ScriptedProvider([item]).complete(slot, messages, **kwargs)
        return await super().complete(slot, messages, **kwargs)


async def setup(tmp_path: Path, *, bad_test=False, two_tasks=False):
    files = {**FILES}
    if bad_test:
        files["server.test.js"] = "const {test}=require('node:test'); test('fails',()=>{throw Error('real failure')});\n"
    provider = RecordingProvider([
        {"tool_calls": [
            {"name": "write_file", "arguments": {"path": path, "content": content}}
            for path, content in files.items()
        ]},
        {"done": True, "summary": "HTTP service", "files": list(files)},
        {"verdict": "pass", "issues": []},
        {"languages": ["JavaScript"], "summary": "Node HTTP application", "blockers": [],
         "config": {"services": [{"name": "web", "runtime": "node", "script": "dev"}]}},
    ])
    data = tmp_path / "data"
    bench = Workbench(
        Gateway(load_models(), provider, data_dir=data), RoleRegistry(load_roles()), data,
        projects_root=tmp_path / "projects", project_auto_push=False,
    )
    project = bench.create_project("Automation")
    run = bench.create_run(project["id"], "HTTP service")
    async with bench.db_session() as session:
        bot = await BotRegistry(session).create(BotCreate(
            display_name="Project Developer", role_template="developer", provider_ref="dashscope",
            model="project-bot-model", slot="coder", secret_ref="DASHSCOPE_API_KEY",
        ))
        await MembershipService(session).add(
            project["id"], MembershipCreate(bot_id=bot.bot_id, role_in_project="coder", is_leader=True),
        )
        if two_tasks:
            tester = await BotRegistry(session).create(BotCreate(
                display_name="Project Tester", role_template="tester", provider_ref="dashscope",
                model="project-tester-model", slot="flagship_alt", secret_ref="DASHSCOPE_API_KEY",
            ))
            await MembershipService(session).add(
                project["id"], MembershipCreate(bot_id=tester.bot_id, role_in_project="tester"),
            )
        await session.commit()
    run.artifacts["spec"] = SpecDoc(features=[SpecItem(
        code="F1", kind="功能", title="HTTP service", priority="P0",
        acceptance=["returns application response"], sources=[],
    )]).model_dump()
    bench._record_approved_baseline(run, "SPEC", run.artifacts["spec"])
    card = TaskCard(
        code="T01", title="HTTP service", kind="impl", module="M1", sources=["F1"],
        description="Build and test the service", write_set=list(files), outputs=list(files),
        depends_on=[], points=2, priority="P0", role="coder",
        acceptance=[AcceptanceCheck(cmd=["npm", "test"], pass_criteria="tests pass", from_criterion="F1")],
    )
    cards = [card]
    if two_tasks:
        content = (
            "const {test}=require('node:test'); const assert=require('node:assert/strict');"
            "test('integrated application',()=>assert.match(require('node:fs').readFileSync('server.js','utf8'),/automation-ok/));\n"
        )
        cards.append(TaskCard(
            code="T02", title="Integration test", kind="test", module="M1", sources=["F1"],
            description="Verify the generated application", write_set=["integration.test.js"], outputs=["integration.test.js"],
            depends_on=["T01"], points=1, priority="P0", role="tester",
            acceptance=[AcceptanceCheck(cmd=["node", "--test", "integration.test.js"], pass_criteria="passes", from_criterion="F1")],
        ))
        provider.queue[3:3] = [
            {"tool_calls": [{"name": "write_file", "arguments": {"path": "integration.test.js", "content": content}}]},
            {"done": True, "summary": "Integration test", "files": ["integration.test.js"]},
            {"verdict": "pass", "issues": []},
        ]
    run.artifacts["plan"] = TaskGraph(tasks=cards).model_dump()
    run.engine.current = "6"
    gate = bench._gate(run, "PLAN基线确认", {"plan": run.artifacts["plan"]})["gate"]
    return bench, run, project, gate, provider


def body(run, gate):
    return {
        "gate_id": gate["id"], "plan_hash": hash_artifact(run.artifacts["plan"]),
        "expected_revision": run.revision, "confirm_local_execution": True,
    }


async def finish(bench, run, *, timeout=90):
    await asyncio.wait_for(asyncio.shield(bench.automation.tasks[run.id]), timeout=timeout)
    return bench.automation.state(run)


async def test_single_approval_runs_every_stage_and_uses_assigned_bot(tmp_path):
    bench, run, project, gate, provider = await setup(tmp_path, two_tasks=True)
    app = create_app()
    app.state.workbench = bench
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start", json=body(run, gate))
            assert response.status_code == 200, response.text
            # An unrelated request cannot borrow the background driver's lease.
            assert not decide_execution(bench, run, "execute").allowed
            duplicate = await client.post(f"/api/runs/{run.id}/automation/start", json=body(run, gate))
            assert duplicate.status_code == 200
            state = await finish(bench, run)
            assert state["status"] == "completed", (state, run.tasks)
            assert run.status == "done"
            assert run.tasks["T01"]["state"] == "done"
            assert run.tasks["T02"]["state"] == "done"
            assert run.tasks["T01"]["assignment"]["assignee_bot_id"] != run.tasks["T02"]["assignment"]["assignee_bot_id"]
            first_task_call = next(call for call in provider.calls if call.get("model") == "project-bot-model")
            assert first_task_call["role"] == "coder"
            assert any(call.get("model") == "project-tester-model" for call in provider.calls)
            assert first_task_call.get("provider_ref") is None  # consumed by Gateway, not forwarded
            assert provider.calls[0]["role"] == "environment_planner"
            assert provider.calls[0]["tools"]
            assert any(
                call.get("role") == "environment_planner" and not call.get("tools")
                for call in provider.calls
            )  # The same role also plans the final application runtime.
            root = Path(project["directory"])
            assert not (bench.run_directory(run) / "wt/T01/.venv").exists()
            configurations = run.artifacts["environment_configurations"]
            assert all(config["languages"] == ["JavaScript/TypeScript"] for config in configurations.values())
            assert (root / "server.js").read_text() == FILES["server.js"]
            assert run.tasks["T01"]["attempt"]["commit"] in checked_git(root, "rev-list", "HEAD").splitlines()
            kinds = [event["kind"] for event in run.events]
            running = next(
                i for i, event in enumerate(run.events)
                if event["kind"] == "task.state_changed" and event["payload"]["to"] == "running"
            )
            assert kinds.index("automation.environment_ready") < kinds.index("task.assigned") < running
            assert kinds.index("automation.environment_selected") < kinds.index("automation.environment_ready")
            statuses = [event["payload"]["status"] for event in run.events if event["kind"] == "automation.state_changed"]
            assert statuses == ["preparing", "executing", "accepting", "starting", "completed"]
            async with httpx.AsyncClient(trust_env=False) as http:
                page = await http.get(state["services"][0]["url"])
            assert page.status_code == 200 and page.text == "automation-ok"
            assert bench.execution_safety_ready is False
            assert not bench.execution_policy.local_execution_authorized
            assert not decide_execution(bench, run, "execute").allowed
    finally:
        await bench.close()


@pytest.mark.parametrize("change", ["no_confirmation", "stale_plan", "stale_revision", "cross_site", "wrong_gate"])
async def test_invalid_approval_has_no_execution_side_effects(tmp_path, change):
    bench, run, project, gate, provider = await setup(tmp_path)
    app = create_app()
    app.state.workbench = bench
    request = body(run, gate)
    headers = {}
    if change == "no_confirmation":
        request["confirm_local_execution"] = False
    elif change == "stale_plan":
        request["plan_hash"] = "0" * 64
    elif change == "stale_revision":
        request["expected_revision"] += 1
    elif change == "wrong_gate":
        request["gate_id"] = "not-the-approved-gate"
    else:
        headers["Origin"] = "https://untrusted.example"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/runs/{run.id}/automation/start", json=request, headers=headers)
        assert response.status_code in {403, 409}, response.text
        assert gate["status"] == "pending"
        assert not run.tasks
        assert not provider.calls
        assert not bench.automation.leases
        assert not (bench.run_directory(run) / "repo").exists()
    finally:
        await bench.close()


async def test_real_test_failure_never_auto_approves_or_starts(tmp_path):
    bench, run, project, gate, provider = await setup(tmp_path, bad_test=True)
    run.limits["orchestrator"]["max_repair_rounds"] = 1
    try:
        await bench.automation.start(run, **{key: value for key, value in body(run, gate).items() if key != "confirm_local_execution"})
        state = await finish(bench, run)
        assert state["status"] == "waiting_decision", state
        assert state["problems"]
        assert run.status != "done"
        assert bench.local_runner.snapshot(project["id"])["status"] != "running"
        assert not any(g["kind"] == "验收确认" and g["status"] == "approved" for g in run.gates)
        assert not bench.automation.leases
    finally:
        await bench.close()


@pytest.mark.parametrize("priority", ["P0", "P1"])
async def test_manual_acceptance_never_auto_approves_or_starts(tmp_path, priority):
    bench, run, project, gate, provider = await setup(tmp_path)
    run.artifacts["spec"]["features"][0]["manual"] = [True]
    run.artifacts["spec"]["features"][0]["priority"] = priority
    bench._record_approved_baseline(run, "SPEC", run.artifacts["spec"])
    try:
        await bench.automation.start(run, **{key: value for key, value in body(run, gate).items() if key != "confirm_local_execution"})
        state = await finish(bench, run)
        assert state["status"] == "blocked", state
        assert "人工验收" in state["error"]
        assert run.status != "done"
        acceptance = next(g for g in run.gates if g["kind"] == "验收确认")
        assert acceptance["payload"]["pass"] is (priority == "P1")
        assert acceptance["status"] == "pending"
        assert bench.local_runner.snapshot(project["id"])["status"] != "running"
        assert not bench.automation.leases
    finally:
        await bench.close()


async def test_failed_test_is_repaired_without_another_approval(tmp_path):
    bench, run, project, gate, provider = await setup(tmp_path, bad_test=True)
    provider.queue[3:3] = [
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "server.test.js", "content": FILES["server.test.js"],
        }}]},
        {"done": True, "summary": "Repair test", "files": ["server.test.js"]},
        {"verdict": "pass", "issues": []},
    ]
    try:
        await bench.automation.start(run, **{key: value for key, value in body(run, gate).items() if key != "confirm_local_execution"})
        state = await finish(bench, run)
        assert state["status"] == "completed", (state, run.tasks)
        assert run.tasks["T01"]["repair_rounds"] == 1
        assert len([g for g in run.gates if g["kind"] == "PLAN基线确认"]) == 1
    finally:
        await bench.close()


async def test_python_commands_use_the_prepared_worktree_environment(tmp_path):
    bench, run, project, gate, provider = await setup(tmp_path)
    files = {
        "index.html": "<!doctype html><title>Python verification</title><h1>Ready</h1>",
        "tests/test_generated.py": (
            "import sys\nfrom pathlib import Path\n"
            "def test_real_environment():\n"
            "    assert Path(sys.executable).parent.parent == Path.cwd() / '.venv'\n"
            "    assert 'Ready' in Path('index.html').read_text()\n"
        ),
    }
    card = run.artifacts["plan"]["tasks"][0]
    card.update(write_set=list(files), outputs=list(files))
    card["acceptance"][0]["cmd"] = ["python", "-m", "pytest", "-q"]
    provider.queue[0] = {"tool_calls": [
        {"name": "write_file", "arguments": {"path": path, "content": content}}
        for path, content in files.items()
    ]}
    provider.queue[1] = {"done": True, "summary": "Static page and Python verification", "files": list(files)}
    provider.queue[3] = {
        "languages": ["HTML"], "summary": "Static application", "blockers": [],
        "config": {"services": [{"name": "web", "runtime": "static"}]},
    }
    try:
        await bench.automation.start(run, **{key: value for key, value in body(run, gate).items() if key != "confirm_local_execution"})
        state = await finish(bench, run, timeout=300)
        assert state["status"] == "completed", (state, run.tasks)
        assert (bench.run_directory(run) / "wt/T01/.venv/pyvenv.cfg").is_file()
        assert (bench.run_directory(run) / "repo/.venv/pyvenv.cfg").is_file()
        configurations = run.artifacts["environment_configurations"]
        assert all(config["languages"] == ["HTML/CSS"] for config in configurations.values())
        assert all(
            target["purpose"] == "verification"
            for config in configurations.values() for target in config["targets"] if target["runtime"] == "python"
        )
    finally:
        await bench.close()


@pytest.mark.parametrize("operation", ["change_plan", "stop"])
async def test_live_approval_cannot_survive_plan_change_or_stop(tmp_path, operation):
    bench, run, project, gate, provider = await setup(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    complete = provider.complete

    async def delayed(*args, **kwargs):
        if kwargs.get("role") != "environment_planner":
            entered.set()
            await release.wait()
        return await complete(*args, **kwargs)

    provider.complete = delayed
    try:
        await bench.automation.start(run, **{key: value for key, value in body(run, gate).items() if key != "confirm_local_execution"})
        await asyncio.wait_for(entered.wait(), timeout=20)
        if operation == "change_plan":
            run.artifacts["plan"]["tasks"][0]["description"] = "Unapproved replacement"
            release.set()
            state = await finish(bench, run)
            assert state["status"] == "blocked"
        else:
            await bench.automation.stop(run)
            assert bench.automation.state(run)["status"] == "interrupted"
            assert run.paused
            assert run.tasks["T01"]["needs_reconciliation"]
        assert not (bench.run_directory(run) / "wt/T01/server.js").exists()
        assert not bench.automation.leases
        assert bench.local_runner.snapshot(project["id"])["status"] != "running"
    finally:
        release.set()
        await bench.close()


async def test_restart_does_not_restore_execution_authority(tmp_path):
    bench, run, project, gate, provider = await setup(tmp_path)
    run.artifacts["automation"] = {"status": "executing"}
    bench._persist_snapshot(run)
    await bench.close()
    restored = Workbench(
        Gateway(load_models(), ScriptedProvider(), data_dir=tmp_path / "data"),
        RoleRegistry(load_roles()), tmp_path / "data", projects_root=tmp_path / "projects",
    )
    try:
        other = restored.runs[run.id]
        assert other.artifacts["automation"]["status"] == "interrupted"
        assert not restored.automation.authorized(other)
        assert not decide_execution(restored, other, "execute").allowed
    finally:
        await restored.close()


async def test_environment_planner_repairs_real_dependency_failure_and_continues(tmp_path):
    bench, run, project, gate, provider = await setup(tmp_path)
    broken = json.loads(FILES["package.json"])
    broken["dependencies"]["local-check"] = "file:./packages/missing"
    provider.queue[0]["tool_calls"][0]["arguments"]["content"] = json.dumps(broken)
    provider.environment_queue = [
        {"tool_calls": [{"name": "prepare_environment", "arguments": {}}]},
        {"done": True, "summary": "Initial environment verified"},
        {"tool_calls": [{"name": "prepare_environment", "arguments": {}}]},
        {"tool_calls": [{"name": "repair_dependency_manifest", "arguments": {
            "path": "package.json", "content": FILES["package.json"],
        }}]},
        {"tool_calls": [{"name": "prepare_environment", "arguments": {}}]},
        {"done": True, "summary": "Corrected local dependency and verified installation"},
    ]
    try:
        await bench.automation.start(run, **{key: value for key, value in body(run, gate).items() if key != "confirm_local_execution"})
        state = await finish(bench, run)
        assert state["status"] == "completed", (state, run.tasks)
        assert (Path(project["directory"]) / "package.json").read_text() == FILES["package.json"]
        repairs = [e for e in run.events if e["kind"] == "automation.environment_manifest_repaired"]
        assert len(repairs) == 1
        assert repairs[0]["payload"]["role"] == "environment_planner"
        assert repairs[0]["payload"]["task_code"] == "T01"
        assert any(
            e["kind"] == "automation.environment_agent" and e["payload"]["repair"]
            for e in run.events
        )
        assert run.tasks["T01"]["attempt"]["commit"] in checked_git(Path(project["directory"]), "rev-list", "HEAD").splitlines()
    finally:
        await bench.close()


@pytest.mark.parametrize("failure", ["fake_success", "tool_failure", "authorization_changed"])
async def test_initial_environment_must_be_verified_before_dispatch(tmp_path, failure):
    bench, run, project, gate, provider = await setup(tmp_path)
    if failure == "fake_success":
        provider.environment_queue = [{"done": True, "summary": "Trust me, installed"}]
    elif failure == "tool_failure":
        from app.workspace.local_run import LocalRunError

        async def fail(*args, **kwargs):
            raise LocalRunError("Unavailable toolchain")

        bench.local_runner._install = fail
    else:
        complete = provider.complete

        async def change(*args, **kwargs):
            result = await complete(*args, **kwargs)
            run.artifacts["plan"]["tasks"][0]["description"] = "Changed without approval"
            return result

        provider.complete = change
    try:
        await bench.automation.start(run, **{key: value for key, value in body(run, gate).items() if key != "confirm_local_execution"})
        state = await finish(bench, run)
        assert state["status"] == "blocked", state
        assert not any(e["kind"] == "task.assigned" for e in run.events)
        assert not any(e["kind"] == "automation.environment_ready" for e in run.events)
        assert bench.local_runner.snapshot(project["id"])["status"] != "running"
        assert not bench.automation.leases
    finally:
        await bench.close()


async def test_stop_during_initial_environment_preparation_cleans_up_without_dispatch(tmp_path):
    from unittest.mock import AsyncMock

    bench, run, project, gate, provider = await setup(tmp_path)
    entered = asyncio.Event()
    cleanup = AsyncMock(wraps=bench.local_runner._cleanup)
    bench.local_runner._cleanup = cleanup

    async def delayed(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    bench.local_runner._install = delayed
    try:
        await bench.automation.start(run, **{key: value for key, value in body(run, gate).items() if key != "confirm_local_execution"})
        await asyncio.wait_for(entered.wait(), timeout=20)
        state = await bench.automation.stop(run)
        assert state["status"] == "interrupted"
        assert not any(e["kind"] in {"task.assigned", "automation.environment_ready"} for e in run.events)
        assert not bench.automation.leases
        cleanup.assert_awaited_once()
    finally:
        await bench.close()
