"""Phase 6A A6: joint offline replay across contract, workspace baseline,
review/rework, budget/auth and dispatch. No paid model boundary is called."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.execution.baseline import hash_artifact
from app.execution.repair_baseline import verify_task_baseline
from app.execution.simulation import ExecutionPolicy
from app.execution.task_contract import resolve_task_contract
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.orchestrator.scheduler import select_tasks
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import (
    DataField, DesignDoc, Interface, Module, SpecDoc, SpecItem, TaskCard, TaskGraph,
)
from app.services import runtime as runtime_module
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workspace.gitops import commit, head_sha
from tests.phase51_support import seed_standard_phase51


class _Provider(ScriptedProvider):
    def __init__(self) -> None:
        super().__init__()
        self.calls_meta: list[dict] = []

    def next_item(self, slot, messages, **kwargs):
        self.calls_meta.append({
            "slot": slot,
            "role": kwargs.get("role"),
            "messages": json.loads(json.dumps(messages, ensure_ascii=False)),
        })
        return super().next_item(slot, messages, **kwargs)


def _spec_design(*, conflict: bool = False):
    spec = SpecDoc(features=[SpecItem(
        code="F1", kind="功能", title="Record contract", priority="P0",
        story="record income and expense", scenario="create record",
        acceptance=[
            "category only income|expense (external contract; 收入/支出 are UI labels)",
            "amount is a positive decimal string with max 2 decimals",
        ],
        sources=[],
    )])
    data = [{
        "code": "D1", "name": "Record", "description": "shared record contract",
        "fields": [
            {"name": "category", "type": "string", "required": True, "description": "income|expense"},
            {"name": "amount", "type": "string", "required": True, "description": "positive decimal string max 2 decimals"},
        ],
        "constraints": [
            "External contract category is income|expense; Chinese labels are presentation only",
            "External contract amount is positive decimal string with at most 2 decimals",
        ],
    }]
    modules = [
        Module(code="M1", name="records", responsibility="create records", sources=["F1"],
               provides=["C1"], data=["Record"]),
        Module(code="M2", name="summary", responsibility="read records", sources=["F1"],
               depends_on=["M1"], provides=[], data=[]),
    ]
    provider = "M1"
    if conflict:
        modules.append(Module(
            code="M3", name="duplicate records", responsibility="duplicate provider", sources=["F1"],
            provides=["C1"], data=["Record"],
        ))
        provider = "M3"
    interfaces = [Interface(
        code="C1", provider=provider, consumers=["M2"],
        inputs=[DataField(name="category", type="string", required=True, description="income|expense")],
        outputs=[DataField(name="record", type="object", required=True, description="Record")],
        errors=[],
    )]
    design = DesignDoc(modules=modules, interfaces=interfaces, data=data)
    return spec, design


def _card(code: str, *, module="M1", write_set=None, outputs=None, depends_on=None, cmd=None):
    write_set = list(write_set or ["src", "tests"])
    return TaskCard(
        code=code, title=f"Task {code}", kind="impl", module=module, sources=["F1"],
        inputs=["C1"], description="Implement contract behavior", write_set=write_set,
        outputs=list(outputs or ["src/record.js"]), depends_on=list(depends_on or []),
        points=1, priority="P0", role="coder",
        acceptance=[AcceptanceCheck(
            cmd=list(cmd or ["node", "--test", "tests/record.test.cjs"]),
            pass_criteria="behavior tests pass", from_criterion="F1",
        )],
    )


async def _workbench(tmp_path, provider, *, execution_policy=None):
    bench = Workbench(
        Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path,
        execution_policy=execution_policy or ExecutionPolicy(local_execution_authorized=True),
        project_auto_push=False,
    )
    project = bench.create_project("phase6a-replay")
    run = bench.create_run(project["id"], "joint offline replay")
    return bench, project, run


def _all_request_text(provider: _Provider) -> str:
    return "\n".join(
        str(message.get("content") or "")
        for call in provider.calls_meta for message in call["messages"]
    )


async def test_phase6a_replay_exposes_original_provider_conflict_before_escalation(tmp_path):
    provider = _Provider()
    provider.queue = [{"done": True, "summary": "must never be called", "files": []}]
    bench, _project, run = await _workbench(tmp_path / "conflict", provider)
    try:
        spec, design = _spec_design(conflict=True)
        run.artifacts["spec"] = spec.model_dump()
        run.artifacts["design"] = design.model_dump()
        impl = _card("T-01", write_set=["src"], outputs=["src/record.js"], depends_on=["T-02"])
        test_task = _card("T-02", write_set=["tests"], outputs=["tests/record.test.cjs"]).model_copy(
            update={"kind": "test", "role": "tester"}
        )
        graph = TaskGraph(tasks=[impl, test_task])
        run.artifacts["plan"] = graph.model_dump()
        bench._materialize_tasks(run)
        repo = bench._ensure_run_repo(run)
        (repo / "src").mkdir(exist_ok=True)
        (repo / "src" / "placeholder.js").write_text("module.exports = 1;\n", encoding="utf-8")
        commit(repo, "seed conflict fixture")
        errors = bench._check_plan_doc(run, graph)
        joined = "\n".join(errors)
        assert "契约提供方冲突 C1" in joined
        assert "M1" in joined and "M3" in joined
        task = run.tasks["T-01"]
        contract = resolve_task_contract(run, task["card"], task)
        assert contract["conflicts"]
        assert any(c["id"] == "C1" for c in contract["conflicts"])
        # Pre-dispatch fails closed with both sources and revision entry; zero
        # model calls and no escalation/auto repair happen.
        task["state"] = "ready"
        result = await bench.execute_task(run, "T-01")
        assert result["kind"] == "任务描述问题"
        assert provider.calls == []
        assert task["last_error"] and "契约" in task["last_error"]
        record = json.loads(Path(task["failure_history"][0]["evidence_path"]).read_text(encoding="utf-8"))
        assert record["stage"] == "contract" and record["exit_code_ran"] is False
        assert await bench.process_auto_rework(run) == []
        # Explicit conflict-resolved design variant is accepted and downstream
        # contract facts are available.
        spec2, design2 = _spec_design(conflict=False)
        assert bench._check_plan_doc(run, graph) != []
        run.artifacts["spec"] = spec2.model_dump()
        run.artifacts["design"] = design2.model_dump()
        assert bench._check_plan_doc(run, graph) == []
        resolved = resolve_task_contract(run, task["card"], task)
        assert resolved["conflicts"] == []
        assert any(i["code"] == "C1" for i in resolved["facts"]["interfaces"])
        assert any(d.get("name") == "Record" for d in resolved["facts"]["data"])
    finally:
        await bench.close()


async def test_phase6a_replay_valid_contract_rework_review_merge_and_downstream_once(tmp_path):
    provider = _Provider()
    bench, _project, run = await _workbench(tmp_path / "valid", provider)
    try:
        spec, design = _spec_design(conflict=False)
        run.artifacts["spec"] = spec.model_dump()
        run.artifacts["design"] = design.model_dump()
        t1 = _card("T-01", module="M1", write_set=["src", "tests"], outputs=["src/record.js"])
        t2 = _card(
            "T-02", module="M2", write_set=["docs", "tests"], outputs=["docs/out.txt"],
            depends_on=["T-01"], cmd=["node", "--test", "tests/downstream.test.cjs"],
        )
        graph = TaskGraph(tasks=[t1, t2])
        run.artifacts["plan"] = graph.model_dump()
        bench._materialize_tasks(run)
        repo = bench._ensure_run_repo(run)
        (repo / "tests").mkdir(parents=True, exist_ok=True)
        (repo / "docs").mkdir(parents=True, exist_ok=True)
        (repo / "tests" / "record.test.cjs").write_text(
            "const {test}=require('node:test');const assert=require('node:assert/strict');"
            "test('shape',()=>{const {createRecord}=require('../src/record');"
            "const r=createRecord({category:'收入',amount:123.45});assert.ok(r.category);assert.ok(r.amount);});\n",
            encoding="utf-8",
        )
        (repo / "tests" / "downstream.test.cjs").write_text(
            "const fs=require('node:fs');const path=require('node:path');const assert=require('node:assert/strict');"
            "require('node:test')('downstream reads published record summary',()=>{"
            "assert.equal(fs.readFileSync(path.join(__dirname,'..','docs','out.txt'),'utf8'),'ready\\n');});\n",
            encoding="utf-8",
        )
        commit(repo, "seed valid contract fixture")
        run.limits["orchestrator"]["max_repair_rounds"] = 2

        provider.queue = [
            # First candidate keeps green tests but violates external contract.
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/record.js",
                "content": "exports.createRecord=(x)=>x; // 收入 numeric 123.45\n",
            }}], "tokens_in": 100, "tokens_out": 20},
            {"done": True, "summary": "first implementation", "files": ["src/record.js"]},
            {"verdict": "fail", "issues": [
                {"text": "category must be income|expense, not Chinese UI label", "blocking": True,
                 "kind": "缺陷", "rule_id": "F1.category", "contract_ref": "F1",
                 "expected": "income|expense", "actual": "收入", "relative_path": "src/record.js"},
                {"text": "amount must be positive decimal string max 2 decimals", "blocking": True,
                 "kind": "缺陷", "rule_id": "F1.amount", "contract_ref": "F1",
                 "expected": "positive decimal string max 2 decimals", "actual": "number 123.45",
                 "relative_path": "src/record.js"},
            ]},
            # Bounded repair within the same baseline.
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/record.js",
                "content": "exports.createRecord=()=>({category:'income', amount:'123.45'});\n",
            }}], "tokens_in": 120, "tokens_out": 20},
            {"done": True, "summary": "repaired contract representation", "files": ["src/record.js"]},
            {"verdict": "pass", "issues": []},
            # Downstream task starts once after upstream merge/published artifact.
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "docs/out.txt", "content": "ready\n",
            }}], "tokens_in": 100, "tokens_out": 20},
            {"done": True, "summary": "downstream written", "files": ["docs/out.txt"]},
            {"verdict": "pass", "issues": []},
        ]
        started = await bench.schedule_once(run)
        assert started == ["T-01", "T-02"]
        assert run.tasks["T-01"]["state"] == "done" and run.tasks["T-02"]["state"] == "done"
        assert started.count("T-02") == 1
        assert (repo / "src" / "record.js").read_text(encoding="utf-8").find("income") >= 0
        assert (repo / "docs" / "out.txt").read_text(encoding="utf-8") == "ready\n"
        # Coder saw the approved interface and shared Record contract, including
        # the concrete review blocker before the repair turn.
        coder_text = "\n".join(
            str(m.get("content") or "")
            for call in provider.calls_meta if call["role"] == "coder"
            for m in call["messages"]
        )
        assert "C1" in coder_text and "income|expense" in coder_text and '"Record"' in coder_text
        assert "positive decimal string" in coder_text
        review_calls = [c for c in provider.calls_meta if c["role"] == "code_reviewer"]
        assert len(review_calls) == 3
        assert any("Record" in str(m.get("content") or "") and "C1" in str(m.get("content") or "")
                   for call in review_calls for m in call["messages"])
        # First candidate command result was green yet review blocked merge; the
        # final accepted task has both real command and review evidence.
        history = run.tasks["T-01"].get("attempt_history") or []
        first_failed = [a for a in history if a.get("status") == "finished_failed"]
        assert first_failed
        assert first_failed[0]["diff_baseline"]
        assert run.tasks["T-02"]["attempt"]["integration_ref_sha"]
        assert head_sha(repo) != ""
        assert len([e for e in run.tasks["T-02"]["evidence"]]) >= 1
        # Baseline trust record still matches the accepted integration version.
        manifest = verify_task_baseline(
            run_dir=bench.run_directory(run), run_id=run.id, code="T-01",
            approved_baseline_hashes=dict(run.approved_baseline_hashes),
            write_set=list(run.tasks["T-01"]["card"]["write_set"]),
            integration_sha=str(run.tasks["T-01"]["attempt"]["integration_ref_sha"]),
        )
        assert Path(manifest["baseline_path"]).exists()
    finally:
        await bench.close()


async def test_phase6a_replay_independent_reverify_passes_via_standard_entry(tmp_path):
    seeded = await seed_standard_phase51(tmp_path)
    bench, run, problem_id = seeded["bench"], seeded["run"], seeded["problem_id"]
    app = create_app()
    app.state.workbench = bench
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            pending = await client.post(
                f"/api/problems/{problem_id}/independent-verification", json={},
                headers={"X-Actor": "owner"},
            )
            assert pending.status_code == 202, pending.text
            scope = pending.json()["authorization_scope"]
            confirmed = await client.post(
                f"/api/problems/{problem_id}/reverify-authorization",
                json={
                    "confirm_reverify": True, "expected_revision": scope["run_revision"],
                    "plan_hash": scope["plan_hash"], "problem_id": problem_id,
                    "task_codes": scope["task_codes"], "check_ids": scope["check_ids"],
                    "budget_limit": scope["budget_limit"], "reason": "Phase 6A replay independent reverify",
                },
                headers={"X-Actor": "owner"},
            )
            assert confirmed.status_code == 202, confirmed.text
            body = confirmed.json()
            assert body["detail"]["problem"]["workflow_state"] == "resolved"
            verification = body["detail"]["verifications"][-1]
            assert verification["result"] == "passed"
            assert verification["reviewer_kind"] == "automation"
            assert body["detail"]["blockers"] == []
        # The released downstream consumer is ready and selected exactly once.
        bench._refresh_ready(run)
        assert run.tasks["T02"]["state"] == "ready"
        graph = TaskGraph.model_validate(run.artifacts["plan"])
        states = {code: task["state"] for code, task in run.tasks.items()}
        picked = select_tasks(graph, states, concurrency=6)
        assert [card.code for card in picked].count("T02") == 1
    finally:
        await bench.close()


async def test_phase6a_replay_rejected_test_edit_survives_restart(tmp_path):
    provider = _Provider()
    bench, _project, run = await _workbench(tmp_path / "baseline", provider)
    try:
        spec, design = _spec_design(conflict=False)
        run.artifacts["spec"] = spec.model_dump()
        run.artifacts["design"] = design.model_dump()
        card = _card("T-01", write_set=["src", "tests"], outputs=["src/record.js"],
                     cmd=["node", "--test", "tests/app.test.cjs"])
        run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
        bench._materialize_tasks(run)
        repo = bench._ensure_run_repo(run)
        (repo / "tests").mkdir(parents=True, exist_ok=True)
        original = (
            "const {test}=require('node:test');const assert=require('node:assert/strict');"
            "test('a',()=>{assert.equal(1,1);});"
            "test('b',()=>{assert.equal(1,1);assert.equal(2,2);});\n"
        )
        weakened = (
            "const {test}=require('node:test');const assert=require('node:assert/strict');"
            "test('a',()=>{assert.equal(1,1);});"
            "test('b',()=>{assert.equal(1,1);});\n"
        )
        (repo / "tests" / "app.test.cjs").write_text(original, encoding="utf-8")
        commit(repo, "seed original tests")
        integration_before = head_sha(repo)
        run.limits["orchestrator"]["max_repair_rounds"] = 1
        provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/record.js", "content": "exports.createRecord=()=>({category:'income',amount:'1.00'});\n",
            }}], "tokens_in": 10, "tokens_out": 2},
            {"done": True, "summary": "first implementation", "files": ["src/record.js"]},
            {"verdict": "fail", "issues": [{"text": "先拒绝一次以保留工作区", "blocking": True, "kind": "缺陷"}]},
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "tests/app.test.cjs", "content": weakened,
            }}], "tokens_in": 10, "tokens_out": 2},
            {"done": True, "summary": "weakened tests", "files": ["tests/app.test.cjs"]},
        ]
        first = await bench.execute_task(run, "T-01")
        assert first["state"] != "done"
        task = run.tasks["T-01"]
        baseline_manifest = Path(task["attempt"]["baseline_manifest"])
        manifest_before = json.loads(baseline_manifest.read_text(encoding="utf-8"))
        wt = Path(task["attempt"]["worktree"])
        assert (Path(task["attempt"]["diff_baseline"]) / "tests" / "app.test.cjs").read_text(encoding="utf-8") == original
        # Second attempt weakens tests and is rejected by the diff gate.
        task["state"] = "ready"
        task["repair_rounds"] = 0
        provider.queue.extend([
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "tests/app.test.cjs", "content": weakened,
            }}]},
            {"done": True, "summary": "weaken again", "files": ["tests/app.test.cjs"]},
        ])
        second = await bench.execute_task(run, "T-01")
        assert second["state"] != "done"
        assert "test-weakened" in task["last_error"]
        assert head_sha(repo) == integration_before
        # Commit the rejected edit on the retained branch and restart platform.
        commit(wt, "historical rejected test edit")
        bench._persist_snapshot(run)
        provider2 = _Provider()
        provider2.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "tests/app.test.cjs", "content": weakened,
            }}]},
            {"done": True, "summary": "retry weakened after restart", "files": ["tests/app.test.cjs"]},
        ]
        bench2 = Workbench(
            Gateway(load_models(), provider2), RoleRegistry(load_roles()), tmp_path / "baseline",
            execution_policy=ExecutionPolicy(local_execution_authorized=True),
            project_auto_push=False,
        )
        try:
            run2 = bench2.runs[run.id]
            task2 = run2.tasks["T-01"]
            task2["state"] = "ready"
            task2["repair_rounds"] = 0
            third = await bench2.execute_task(run2, "T-01")
            assert third["state"] != "done"
            assert "test-weakened" in task2["last_error"]
            assert head_sha(repo) == integration_before
            manifest_after = json.loads(baseline_manifest.read_text(encoding="utf-8"))
            assert manifest_after["entries"] == manifest_before["entries"]
            assert manifest_after["created_at"] == manifest_before["created_at"]
            manifest = verify_task_baseline(
                run_dir=bench2.run_directory(run2), run_id=run2.id, code="T-01",
                approved_baseline_hashes=dict(run2.approved_baseline_hashes),
                write_set=list(task2["card"]["write_set"]),
                integration_sha=str(task2["attempt"]["integration_ref_sha"]),
            )
            assert (Path(manifest["baseline_path"]) / "tests" / "app.test.cjs").read_text(encoding="utf-8") == original
        finally:
            await bench2.close()
    finally:
        await bench.close()


async def test_phase6a_replay_budget_auth_refusal_has_zero_model_calls_and_no_auto_repair(tmp_path):
    provider = _Provider()
    provider.queue = [{"done": True, "summary": "must not run", "files": []}]
    bench, _project, run = await _workbench(tmp_path / "refuse", provider)
    try:
        spec, design = _spec_design(conflict=False)
        run.artifacts["spec"] = spec.model_dump()
        run.artifacts["design"] = design.model_dump()
        card = _card("T-01")
        run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
        bench._materialize_tasks(run)
        repo = bench._ensure_run_repo(run)
        (repo / "src").mkdir(exist_ok=True)
        (repo / "src" / "placeholder.js").write_text("module.exports=1;\n", encoding="utf-8")
        commit(repo, "seed refusal fixture")
        run.limits["orchestrator"]["run_token_budget"] = 100
        result = await bench.execute_task(run, "T-01")
        assert result["kind"] == "预算耗尽"
        assert provider.calls == []
        assert not (repo / "src" / "record.js").exists()
        ledger = json.loads((bench.run_directory(run) / "budget_ledger.json").read_text(encoding="utf-8")) if (bench.run_directory(run) / "budget_ledger.json").exists() else {"records": {}}
        assert ledger["records"] == {}
        # Auto-rework disabled means no external repair problem execution starts.
        assert await bench.process_auto_rework(run) == []

        # Revoked legacy authorization blocks scheduling before any paid request.
        task = run.tasks["T-01"]
        task["state"] = "ready"
        run.limits["orchestrator"]["run_token_budget"] = 20_000_000
        bench.execution_policy = ExecutionPolicy(local_execution_authorized=False)
        with pytest.raises(Exception):
            await bench.schedule_once(run)
        assert provider.calls == []
    finally:
        await bench.close()
