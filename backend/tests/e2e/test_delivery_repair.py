import json
import shutil
from pathlib import Path

import pytest

from app.schemas.docs import DesignDoc
from tests.e2e.test_project_automation import body, finish, setup


@pytest.mark.skipif(not shutil.which("node") or not (
    Path(__file__).resolve().parents[3] / "frontend/node_modules/miniprogram-compiler"
).is_dir(), reason="requires platform frontend dependencies and Node")
async def test_missing_route_requires_scoped_approval_then_only_repairs_new_card(tmp_path):
    bench, run, project, gate, provider = await setup(tmp_path, two_tasks=True)
    try:
        run.artifacts["design"] = DesignDoc(modules=[{
            "code": "M1", "name": "Ledger", "responsibility": "mini program", "sources": ["F1"],
        }]).model_dump()
        bench._record_approved_baseline(run, "DESIGN", run.artifacts["design"])
        files = {"app.js": "App({});\n", "app.json": '{"pages":["pages/home/index"]}\n'}
        card = run.artifacts["plan"]["tasks"][0]
        card["write_set"] = [*card["write_set"], *files]
        card["outputs"] = list(card["write_set"])
        provider.queue[0]["tool_calls"].extend({"name": "write_file", "arguments": {
            "path": path, "content": text}} for path, text in files.items())
        provider.queue.pop()
        async def start(plan_gate):
            fields = {k:v for k,v in body(run, plan_gate).items() if k != "confirm_local_execution"}
            await bench.automation.start(run, **fields)
            return await finish(bench, run, timeout=210)
        state = await start(gate)
        assert state["status"] == "waiting_decision", state
        assert "acceptance" not in run.artifacts
        attempts = {k:t["attempt"]["attempt_id"] for k,t in run.tasks.items()}
        candidate = run.gates[-1]
        code, = candidate["payload"]["delivery_repair"]["codes"]
        assert code not in run.tasks and not bench.automation.leases
        test = f"tests/{code.lower()}.test.js"
        repair = {
            "project.config.json": json.dumps({"compileType":"miniprogram","miniprogramRoot":"./"}),
            "pages/home/index.js": "Page({data:{name:'账本'}});\n",
            "pages/home/index.wxml": "<view>{{name}}</view>\n",
            test: "const assert=require('node:assert');global.Page=p=>assert.equal(p.data.name,'账本');require('../pages/home/index.js');",
        }
        assert set(candidate["payload"]["plan"]["tasks"][-1]["write_set"]) == set(repair)
        await bench.resolve_gate(run, candidate["id"], "approve", {}, expected_revision=run.revision)
        assert not bench.automation.leases
        provider.queue.extend([
            {"tool_calls":[{"name":"write_file","arguments":{"path":k,"content":v}} for k,v in repair.items()]},
            {"done":True,"summary":"repair","files":list(repair)},
            {"verdict":"pass","issues":[]},
        ])
        final = await start(candidate)
        assert final["status"] == "completed", (final.get("error"), run.tasks[code].get("last_error"))
        assert run.artifacts["delivery_check"]["compiled"]
        assert final["phase"] == "external_preview" and not final["services"]
        assert all(run.tasks[k]["attempt"]["attempt_id"] == v for k,v in attempts.items())
    finally:
        await bench.close()
