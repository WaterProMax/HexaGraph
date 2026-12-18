"""Fixed model replies, real Node checks and Git: automatic failure to repair."""

from __future__ import annotations

import shutil

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.baseline import hash_artifact
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.docs import TaskCard, TaskGraph
from app.schemas.rework import DecisionSubmit, ExecuteSubmit, VerificationSubmit
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.rework.service import ReworkService


@pytest.mark.skipif(not shutil.which("node"), reason="Node is required")
async def test_actual_failed_command_is_reported_repaired_and_reverified(tmp_path):
    provider = ScriptedProvider([])
    bench = Workbench(Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path / "data",
                      execution_policy=ExecutionPolicy(local_execution_authorized=True), project_auto_push=False)
    try:
        project = bench.create_project("failure tools")
        run = bench.create_run(project["id"], "addition")
        provider.queue.clear()
        card = TaskCard(
            code="T-01", title="Addition", kind="impl", module="M1", sources=["F1"],
            description="add returns a+b", write_set=["src/calc.cjs", "tests/calc.test.cjs"],
            outputs=["src/calc.cjs", "tests/calc.test.cjs"], points=1, priority="P0", role="coder",
            acceptance=[{"cmd": ["node", "--test", "tests/calc.test.cjs"], "pass_criteria": "real assertions pass", "from_criterion": "F1"}],
        )
        run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
        run.limits["orchestrator"]["max_repair_rounds"] = 1
        bench._materialize_tasks(run)
        provider.queue.extend([
            {"tool_calls": [
                {"name": "write_file", "arguments": {"path": "src/calc.cjs", "content": "exports.add = () => 4;\n"}},
                {"name": "write_file", "arguments": {"path": "tests/calc.test.cjs", "content": "const {test}=require('node:test'); const assert=require('node:assert/strict'); test('sum',()=>assert.equal(require('../src/calc.cjs').add(2,3),5));\n"}},
            ]},
            {"done": True, "summary": "files ready", "files": ["src/calc.cjs", "tests/calc.test.cjs"]},
            {"verdict": "fail", "issues": [{"text": "add returns wrong result", "kind": "缺陷", "blocking": True}]},
        ])
        await bench.execute_task(run, "T-01")
        service = ReworkService(bench)
        problems = (await service.list_for_run(run.id))["items"]
        assert len(problems) == 1
        output = run.tasks["T-01"]["prev_output"]
        assert "not ok" in output or "✖" in output or "ERR_ASSERTION" in output
        assert problems[0]["evidence_refs"]
        decided = await service.decide(problems[0]["problem_id"], DecisionSubmit(
            decision="approve", reason="fix actual failing assertion", expected_revision=problems[0]["revision"],
        ), actor="owner")
        provider.queue.extend([
            {"tool_calls": [{"name": "write_file", "arguments": {"path": "src/calc.cjs", "content": "exports.add = (a,b) => a+b;\n"}}]},
            {"done": True, "summary": "fixed", "files": ["src/calc.cjs"]},
            {"verdict": "pass", "issues": []},
        ])
        executed = await service.execute(problems[0]["problem_id"], ExecuteSubmit(
            expected_revision=decided["problem"]["revision"], idempotency_key="real-tool-repair",
        ), actor="owner")
        assert executed["execution"]["status"] == "succeeded", executed
        task = run.tasks["T-01"]
        attempt = task["attempt"]
        evidence = [item["path"] for item in task["evidence"] if item["kind"] == "command"]
        verified = await service.verify(problems[0]["problem_id"], VerificationSubmit(
            task_code="T-01", check_id="T-01:acceptance", attempt_id=attempt["attempt_id"],
            input_fingerprint=hash_artifact(task["card"]), integration_sha=attempt["integration_head"],
            evidence_refs=evidence, result="passed", reviewer="independent-check", reviewer_kind="independent_reviewer",
        ), actor="owner")
        assert verified["problem"]["workflow_state"] == "resolved"
        assert (bench.run_directory(run) / "repo/src/calc.cjs").read_text() == "exports.add = (a,b) => a+b;\n"
        assert len(task["attempt_history"]) >= 2
    finally:
        await bench.close()
