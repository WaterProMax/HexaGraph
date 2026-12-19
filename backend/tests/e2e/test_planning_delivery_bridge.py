"""Offline bridge: one reviewed discussion graph, separate approvals, real local HTTP."""

from collections import Counter
import json

from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.discussion import planning
from app.discussion.decision import decision_package_digest
from app.discussion.models import DecisionPackage, DiscussionBudget, DiscussionSession
from app.discussion.planning_v2_1 import v21_controlled_payloads
from app.discussion.session_store import DiscussionSessionStore
from app.execution.baseline import hash_artifact
from app.execution.run_profile import PROFILE_GRANTED, PROFILE_LEGACY, run_execution_profile
from app.llm.gateway import Gateway
from app.main import create_app
from app.services.runtime import RunState, Workbench
from app.settings import load_models, load_roles
from tests.e2e.test_project_automation import RecordingProvider, finish
from tests.integration import test_planning_v2 as fixtures
from tests.integration.test_discussion_plan_api import REVIEW_ARCH, REVIEW_QUALITY


FILES = {
    "W1": {
        "record.js": (
            "let value; exports.save = x => { value = x; return 'saved'; }; "
            "exports.read = () => value;\n"
        ),
        "package.json": json.dumps({
            "name": "record", "version": "1.0.0",
            "scripts": {"dev": "node server.js", "test": "node --test record.test.js"},
        }),
    },
    "W2": {
        "record.test.js": (
            "const record = require('./record'); const assert = require('node:assert/strict');\n"
            "require('node:test').test('save and read', () => {"
            "assert.equal(record.save('entry'), 'saved'); assert.equal(record.read(), 'entry'); });\n"
        ),
    },
    "W3": {
        "server.js": (
            "const record = require('./record'); record.save('entry');\n"
            "require('node:http').createServer((req, res) => res.end(record.read()))"
            ".listen(Number(process.env.PORT), process.env.HOST);\n"
        ),
    },
}


def _responses():
    # Adapt the model inputs before planning. No graph is installed by this test.
    packages = fixtures._packages()
    tasks = fixtures._task_outputs()
    strategy = fixtures._strategy()
    for check in strategy["verification"]:
        check["environment"] = "node"
    for assignment in packages["assignments"]:
        code = assignment["package_code"]
        paths = list(FILES[code])
        assignment.update(deliverables=paths, write_ownership=paths)
        task = tasks[code]["tasks"][0]
        task.update(write_set=paths, outputs=paths)
        task["acceptance"][0]["cmd"] = ["node", "--test" if code == "W2" else "--check", paths[0]]
    tasks["W2"]["tasks"][0]["inputs"] = ["record.js"]
    for code in ("W1", "W2"):
        tasks[code]["handoffs"][0].update(artifact="record.js", evidence="W1 提供 record.js 给 W2")
    tasks["W1"]["handoffs"].append({
        "artifact": "record.js", "task_code": "L1", "direction": "provide",
        "other_package": "W3", "evidence": "W3 调用记录模块",
    })
    tasks["W3"]["handoffs"].append({
        "artifact": "record.js", "task_code": "L1", "direction": "consume",
        "other_package": "W1", "evidence": "W3 调用记录模块",
    })
    technical = fixtures._technical_review()
    technical["coverage"][0]["check_object"] = "W2-01 消费 W1-01 的 record.js"
    technical["coverage"][-1]["check_object"] = "record.js 到 server.js 的交付链路"
    replies = v21_controlled_payloads({
        "understanding": fixtures._understanding(), "strategy": strategy, "packages": packages,
        "tasks": tasks, "product_review": fixtures._product_review(), "technical_review": technical,
    }, design=fixtures.DESIGN)
    replies["06_product"] = replies.pop("product_review")
    replies["07_technical"] = replies.pop("technical_review")
    return {f"planning_v2_{key}": [value] for key, value in replies.items()}


class BridgeProvider(RecordingProvider):
    def __init__(self):
        super().__init__([{"spec": fixtures.SPEC}, fixtures.DESIGN, REVIEW_ARCH, REVIEW_QUALITY])
        self.planner = fixtures.V2Provider(_responses())
        self.work = {"coder": ["W1", "W3"], "tester": ["W2"]}

    def next_item(self, slot, messages, **kwargs):
        if kwargs.get("discussion_operation", "").startswith("planning_v2_"):
            return self.planner.next_item(slot, messages, **kwargs)
        role = kwargs.get("role")
        if role in self.work:
            files = FILES[self.work[role][0]]
            if messages[-1]["role"] == "tool":
                self.work[role].pop(0)
                return {"done": True, "summary": "record service", "files": list(files)}
            return {"tool_calls": [
                {"name": "write_file", "arguments": {"path": path, "content": content}}
                for path, content in files.items()
            ]}
        if role == "code_reviewer":
            return {"verdict": "pass", "issues": []}
        if role == "environment_planner":
            return {"languages": ["JavaScript"], "summary": "HTTP", "blockers": [],
                    "config": {"services": [{"name": "web", "runtime": "node", "script": "dev"}]}}
        return super().next_item(slot, messages, **kwargs)


async def _team(client, project_id):
    bots = {}
    for role, template in (("leader", "leader"), ("pm", "pm"), ("coder", "backend"), ("tester", "tester")):
        bot = fixtures._bot_body(role, template)
        bot["model"] = f"bridge-{role}"
        bots[role] = (await client.post("/api/bots", json=bot)).json()["bot_id"]
        response = await client.post(f"/api/projects/{project_id}/memberships", json={
            "bot_id": bots[role], "role_in_project": role, "is_leader": role == "leader",
        })
        assert response.is_success, response.text
    return bots


async def _approve(client, run, kind):
    gate = run.gates[-1]
    assert (gate["kind"], gate["status"]) == (kind, "pending"), gate
    response = await client.post(f"/api/gates/{gate['id']}/resolve", json={
        "decision": "approve", "payload": {}, "expected_revision": run.revision,
    })
    assert response.is_success, response.text
    assert gate["status"] == "approved"


async def _approved_session(bench, project_id, bots):
    requirement = "保存记录后显示成功提示，重新打开可读取"
    fields = dict(
        session_id="S-bridge", decision_id="D-bridge", requirement_snapshot_hash=hash_artifact(requirement),
        proposal_ids=["p1"], dissent_items=[], hard_gate_summary={"coverage": True}, body_md=requirement,
    )
    record = DiscussionSession(
        session_id=fields["session_id"], project_id=project_id, leader_bot_id=bots["leader"],
        participant_bot_ids=list(bots.values()), status="approved", current_round=1,
        budget=DiscussionBudget(), requirement_text=requirement, planning_version=2,
        requirement_snapshot_hash=fields["requirement_snapshot_hash"],
        decision_package=DecisionPackage(**fields, sha256=decision_package_digest(fields)),
    )
    async with bench.db_session() as db:
        await DiscussionSessionStore(db).create(record)
        await db.commit()
    return record.session_id


def _dispatches(run):
    return Counter(
        event["payload"]["code"] for event in run.events
        if event["kind"] == "task.state_changed" and event["payload"]["to"] == "running"
    )


async def _confirmed_start(client, run_id, *, execute, auto_accept, launch):
    snapshot = (await client.get(f"/api/runs/{run_id}")).json()
    gate = next(g for g in reversed(snapshot["gates"]) if g["kind"] == "PLAN基线确认")
    if gate["status"] != "approved" or not (execute and auto_accept and launch):
        return None
    artifacts = (await client.get(f"/api/runs/{run_id}/artifacts")).json()
    return await client.post(f"/api/runs/{run_id}/automation/start", json={
        "gate_id": gate["id"], "plan_hash": hash_artifact(artifacts["plan"]),
        "expected_revision": snapshot["revision"], "confirm_local_execution": True,
    })


async def test_v21_approved_plan_reaches_local_start(tmp_path):
    provider = BridgeProvider()
    data = tmp_path / "data"
    bench = Workbench(
        Gateway(load_models(), provider, data_dir=data), RoleRegistry(load_roles()), data,
        projects_root=tmp_path / "projects", project_auto_push=False,
    )
    app = create_app()
    app.state.workbench = bench
    requests = []

    async def record_start(request):
        if request.url.path.endswith("/automation/start"):
            requests.append(request.url.path)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test",
                               event_hooks={"request": [record_start]}) as client:
            project_id = bench.create_project("Bridge")["id"]
            bots = await _team(client, project_id)
            sid = await _approved_session(bench, project_id, bots)
            response = await client.post(f"/api/discussion-sessions/{sid}/design",
                                         headers={"X-Bot-Id": bots["leader"]},
                                         json={"retry": False, "planning_version": 2, "planning_protocol": "2.1"})
            assert response.status_code == 202, response.text
            run_id = response.json()["run_id"]
            await planning.wait_discussion_design(bench, run_id)
            run = bench.runs[run_id]
            assert run_execution_profile(run) == PROFILE_LEGACY
            async with bench.db_session() as db:
                frozen = await DiscussionSessionStore(db).get(sid)
                assert (frozen.planning_version, frozen.planning_protocol) == (2, "2.1")
            await _approve(client, run, "DESIGN基线确认")
            state = run.artifacts["planning_v2"]
            assert state["status"] == "passed", (state.get("message"), state.get("errors"))
            gate = run.gates[-1]
            assert (gate["kind"], gate["status"]) == ("PLAN基线确认", "pending")
            assert state["planning_protocol"] == gate["payload"]["planning_protocol"] == "2.1"
            version = state["final_plan_version"]
            assert version == gate["payload"]["plan_version"] == state["current_plan_version"]
            for role in ("product", "technical"):
                review = state["reviews"][role]["output"]
                assert (review["plan_version"], review["verdict"]) == (version, "pass")
            graph = state["versions"][str(version)]["task_graph"]
            digest = hash_artifact(graph)
            assert digest == hash_artifact(run.artifacts["plan"])
            assert not run.tasks and not _dispatches(run)
            consent = dict(execute=True, auto_accept=True, launch=True)
            assert await _confirmed_start(client, run_id, **consent) is None
            assert not requests
            await _approve(client, run, "PLAN基线确认")
            assert run.approved_baseline_hashes["PLAN"] == digest
            cards = {task["code"]: task for task in graph["tasks"]}
            assert set(run.tasks) == set(cards) == {"W1-01", "W2-01", "W3-01"}
            assert not _dispatches(run)
            for scope in consent:
                assert await _confirmed_start(client, run_id, **{**consent, scope: False}) is None
            assert not requests
            body = {"gate_id": gate["id"], "plan_hash": digest, "expected_revision": run.revision,
                    "confirm_local_execution": True}
            for change in ({"plan_hash": "0" * 64}, {"expected_revision": run.revision - 1}):
                rejected = await client.post(f"/api/runs/{run_id}/automation/start", json={**body, **change})
                assert rejected.status_code == 409, rejected.text
                assert not _dispatches(run) and not bench.automation.leases
            # Independent negative fixture; never change the approved run's profile.
            isolated = RunState(id="isolated", project_id=project_id, idea="isolated",
                                limits=bench.limits, execution_profile=PROFILE_GRANTED)
            bench.runs[isolated.id] = isolated
            rejected = await client.post(f"/api/runs/{isolated.id}/automation/start", json=body)
            assert rejected.status_code == 409 and "隔离执行授权" in rejected.text
            assert not _dispatches(isolated) and not _dispatches(run) and not bench.automation.leases
            started = await _confirmed_start(client, run_id, **consent)
            assert started.status_code == 200 and started.json()["run_id"] == run_id, started.text
            result = await finish(bench, run)
            assert result["status"] == "completed", result
            assert run.status == "done" and hash_artifact(run.artifacts["plan"]) == digest
            assert _dispatches(run) == Counter({code: 1 for code in cards})
            for code, card in cards.items():
                task = run.tasks[code]
                assert task["state"] == "done" and task["card"] == card
                assert task["assignment"]["assignee_bot_id"] == bots[card["role"]]
            for role in ("coder", "tester"):
                assert any(call.get("model") == f"bridge-{role}" for call in provider.calls)
            assert any(g["kind"] == "验收确认" and g["status"] == "approved" for g in run.gates)
            statuses = [e["payload"]["status"] for e in run.events if e["kind"] == "automation.state_changed"]
            assert statuses[-3:] == ["accepting", "starting", "completed"]
            async with AsyncClient(trust_env=False) as http:
                page = await http.get(result["services"][0]["url"])
                assert page.status_code == 200 and page.text == "entry"
    finally:
        await bench.close()
