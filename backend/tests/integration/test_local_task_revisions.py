from __future__ import annotations

import copy

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.execution.baseline import hash_artifact
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.schemas.docs import SpecDoc
from app.schemas.rework import ProblemCreate
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.tools.taskset import TaskRevisionRequested, TaskToolset
from app.workflow.rework.plan_repair import repair_plan_dependencies
from app.workflow.rework.service import ReworkService
from app.workflow.rework.task_revision import TaskRevisionPatch, revise_card
from tests.unit.test_recovery_plan_dependencies import recovery_design, recovery_graph


@pytest.mark.parametrize("automated", [False, True])
async def test_group_proposal_is_read_only_until_owner_adopts_and_preserves_history_and_credit(tmp_path, automated):
    bench = Workbench(Gateway(load_models(), ScriptedProvider([])), RoleRegistry(load_roles()), tmp_path,
                      execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True), project_auto_push=False)
    try:
        run = bench.create_run(bench.create_project("local proposal")["id"], "accounting")
        graph, _ = repair_plan_dependencies(recovery_graph(), recovery_design())
        for card in graph.tasks:
            card.acceptance[0].cmd = ["node", "--check", card.outputs[0]]
        run.artifacts.update(plan=graph.model_dump(), design=recovery_design().model_dump(), spec=SpecDoc(features=[{
            "code": "F1", "kind": "功能", "title": "accounting", "acceptance": ["works"], "sources": ["S1"], "priority": "P0",
        }]).model_dump())
        for key in ("SPEC", "DESIGN", "PLAN"):
            bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
        bench._materialize_tasks(run)
        original = copy.deepcopy(run.artifacts["plan"])
        hashes = dict(run.approved_baseline_hashes)
        run.tasks["FIXTURE"].update(state="done", tokens_used=789)
        run.artifacts["task_budget_extensions"] = [{"task_code": "FIXTURE", "plan_hash": hashes["PLAN"], "additional_tokens": 500_000, "actor": "owner"}]
        ids, patches = [], []
        for code in ("CORE", "BUSINESS"):
            task = run.tasks[code]
            task.update(state="needs_human", tokens_used=123, attempt_history=[{"attempt_id": code + "-old"}])
            problem = await ReworkService(bench).report(run.id, ProblemCreate(kind="plan_gap", title="test scope missing", detail="need real behavioral assertions", task_code=code,
                source_refs=[{"kind": "task", "id": code}]), actor="execution")
            pid = problem["problem"]["problem_id"]
            ids.append(pid)
            await ReworkService(bench).submit_diagnosis(pid, {"candidate_kind": "plan_gap", "facts": ["missing test scope"], "target_candidates": [{"kind": "task", "id": code}]}, actor="planner")
            bench._gate(run, "重排提案", {"task": code})
            path = f"tests/{code.lower()}.test.js"
            patches.append({"task_code": code, "expected_card_hash": hash_artifact(task["card"]), "description": "明确输入输出；导入真实业务模块执行断言", "write_set": [*task["card"]["write_set"], path],
                            "acceptance": [{"cmd": ["node", "--test", path], "pass_criteria": "behavior passes", "from_criterion": "F1"}]})
            if automated:
                task["revision_request"] = {"patch": patches[-1], "reason": f"test {code}"}
                run.gates[-1]["payload"].update(local_revision_required=True, problem_id=pid)
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            if automated:
                from app.workflow.rework.task_revision import stage_revision_batch

                run.tasks["BUSINESS"]["state"] = "running"
                assert await stage_revision_batch(bench, run) is None
                run.tasks["BUSINESS"]["state"] = "needs_human"
                candidate = await stage_revision_batch(bench, run)
                assert candidate and not candidate["adopted"] and not candidate["executed"]
                assert [item["reason"] for item in candidate["changes"]] == ["test CORE", "test BUSINESS"]
                assert await stage_revision_batch(bench, run) is None
                assert [g["payload"]["related_problem_ids"] for g in run.gates if g["status"] == "pending"] == [ids]
            else:
                proposed = await client.post(f"/api/runs/{run.id}/task-revisions", headers={"X-Bot-Id": "planner"}, json={
                    "expected_revision": run.revision, "expected_plan_hash": hashes["PLAN"], "problem_ids": ids, "patches": patches, "reason": "局部补齐两项验收",
                })
                assert proposed.status_code == 201, proposed.text
                assert proposed.json()["adopted"] is False
            assert run.artifacts["plan"] == original
            assert run.approved_baseline_hashes == hashes
            conflict = await client.post(f"/api/runs/{run.id}/task-revisions", headers={"X-Bot-Id": "planner"}, json={
                "expected_revision": run.revision, "expected_plan_hash": hashes["PLAN"], "problem_ids": ids, "patches": patches, "reason": "must not overwrite pending proposal",
            })
            assert conflict.status_code == 409
            views = [(await client.post(f"/api/problems/{pid}/route-preview", json={})).json() for pid in ids]
            assert views[0]["candidate"]["candidate_id"] == views[1]["candidate"]["candidate_id"]
            assert len(views[0]["plan_changes"]) == 2
            gate = views[0]["candidate"]
            bot = await client.post(f"/api/gates/{gate['gate_id']}/resolve", headers={"X-Bot-Id": "planner"}, json={"decision": "approve", "expected_revision": run.revision})
            assert bot.status_code == 403
            adopted = await client.post(f"/api/gates/{gate['gate_id']}/resolve", json={"decision": "approve", "expected_revision": run.revision, "payload": {"reason": "owner reviewed both diffs"}})
            assert adopted.status_code == 200, adopted.text
        assert run.approved_baseline_hashes["SPEC"] == hashes["SPEC"]
        assert run.approved_baseline_hashes["DESIGN"] == hashes["DESIGN"]
        assert run.approved_baseline_hashes["PLAN"] != hashes["PLAN"]
        for code in ("CORE", "BUSINESS"):
            assert run.tasks[code]["tokens_used"] == 123
            assert run.tasks[code]["attempt_history"] == [{"attempt_id": code + "-old"}]
        assert run.tasks["FIXTURE"]["state"] == "done"
        assert run.tasks["FIXTURE"]["tokens_used"] == 789
        assert bench.task_token_limit(run, run.tasks["FIXTURE"]) == 2_000_000
        assert not any(g["status"] == "pending" and g["kind"] == "重排提案" for g in run.gates)
        assert not bench.automation.tasks
    finally:
        await bench.close()


async def test_selected_pending_gap_cards_are_explicit_bounded_and_atomic(tmp_path):
    from app.schemas.common import AcceptanceCheck
    from app.settings import validate_config

    validate_config()
    bench = Workbench(Gateway(load_models(), ScriptedProvider([])), RoleRegistry(load_roles()), tmp_path,
                      execution_policy=ExecutionPolicy(local_execution_authorized=True), project_auto_push=False)
    try:
        run = bench.create_run(bench.create_project("multi gap")["id"], "accounting")
        graph, _ = repair_plan_dependencies(recovery_graph(), recovery_design())
        by_code = {card.code: card for card in graph.tasks}
        for card in graph.tasks:
            card.acceptance[0].cmd = ["node", "--check", card.outputs[0]]
        by_code["CORE"].acceptance = [AcceptanceCheck(cmd=["node", "--test", "tests/core.test.js"],
                                                      pass_criteria="behavior", from_criterion="F1")]
        by_code["BUSINESS"].acceptance = [AcceptanceCheck(cmd=["node", "--test", "tests/business.test.js"],
                                                          pass_criteria="behavior", from_criterion="F1")]
        by_code["BUSINESS"].depends_on = ["FIXTURE"]
        run.artifacts.update(plan=graph.model_dump(), design=recovery_design().model_dump(), spec=SpecDoc(features=[{
            "code": "F1", "kind": "功能", "title": "accounting", "acceptance": ["works"], "sources": ["S1"], "priority": "P0",
        }]).model_dump())
        for key in ("SPEC", "DESIGN", "PLAN"):
            bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
        bench._materialize_tasks(run)
        original = copy.deepcopy(run.artifacts["plan"])
        plan_hash = hash_artifact(original)
        run.tasks["CORE"].update(state="needs_human", tokens_used=55, attempt_history=[{"attempt_id": "core-old"}])
        service = ReworkService(bench)
        problem = (await service.report(run.id, ProblemCreate(
            kind="plan_gap", title="test scope missing", detail="missing behavioral test scope", task_code="CORE",
            source_refs=[{"kind": "task", "id": "CORE"}]), actor="execution"))["problem"]
        pid = problem["problem_id"]
        await service.submit_diagnosis(pid, {"candidate_kind": "plan_gap", "facts": ["missing test scope"],
            "target_candidates": [{"kind": "task", "id": "CORE"}]}, actor="planner")
        preview = await service.preview(pid)
        assert preview["plan"]["route"] == "plan_rework"
        options = preview["revision_options"]
        assert options["cards"]["CORE"]["expected_card_hash"] == hash_artifact(run.tasks["CORE"]["card"])
        gaps = {item["task_code"]: item for item in options["pending_gap_candidates"]}
        assert gaps["BUSINESS"]["missing_paths"] == ["tests/business.test.js"]
        assert gaps["BUSINESS"]["expected_card_hash"] == hash_artifact(run.tasks["BUSINESS"]["card"])
        assert "CORE" not in gaps
        core_patch = {"task_code": "CORE", "expected_card_hash": hash_artifact(run.tasks["CORE"]["card"]),
                      "description": "明确输入输出与数据目录契约，创建 tests/core.test.js 验证真实行为。",
                      "write_set": [*run.tasks["CORE"]["card"]["write_set"], "tests/core.test.js"]}
        business_patch = {"task_code": "BUSINESS", "expected_card_hash": hash_artifact(run.tasks["BUSINESS"]["card"]),
                          "description": "明确业务行为并创建 tests/business.test.js 验证页面契约。",
                          "write_set": [*run.tasks["BUSINESS"]["card"]["write_set"], "tests/business.test.js"]}
        base = {"expected_revision": run.revision, "expected_plan_hash": plan_hash, "problem_ids": [pid],
                "reason": "补齐两项同一类行为测试缺口"}
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            url = f"/api/runs/{run.id}/task-revisions"
            # A pending card is never auto-added: it must be explicitly selected.
            missing_selection = await client.post(url, headers={"X-Actor": "owner"},
                json={**base, "patches": [core_patch, business_patch]})
            assert missing_selection.status_code == 422, missing_selection.text
            # Fixing only the main task still reports the remaining whole-plan gap.
            main_only = await client.post(url, headers={"X-Actor": "owner"},
                json={**base, "patches": [core_patch]})
            assert main_only.status_code == 422, main_only.text
            assert "BUSINESS" in main_only.json()["detail"]
            # A pending card cannot be revised without a linked failed/needs_human main patch.
            gap_only = await client.post(url, headers={"X-Actor": "owner"},
                json={**base, "selected_gap_tasks": ["BUSINESS"], "patches": [business_patch]})
            assert gap_only.status_code == 422, gap_only.text
            # Unrelated pending cards, broad paths, acceptance rewrites and stale hashes reject the whole batch.
            unrelated_hash = hash_artifact(run.tasks["FIXTURE"]["card"])
            unrelated = {"task_code": "FIXTURE", "expected_card_hash": unrelated_hash,
                         "description": "无关的说明", "write_set": [*run.tasks["FIXTURE"]["card"]["write_set"], "tests/fixture-extra.test.js"]}
            rejected = await client.post(url, headers={"X-Actor": "owner"},
                json={**base, "selected_gap_tasks": ["BUSINESS", "FIXTURE"], "patches": [core_patch, business_patch, unrelated]})
            assert rejected.status_code == 422, rejected.text
            for bad_patch in [
                {**business_patch, "write_set": [*run.tasks["BUSINESS"]["card"]["write_set"], "tests/**"]},
                {**business_patch, "write_set": [*run.tasks["BUSINESS"]["card"]["write_set"], "src/escape.js"]},
                {**business_patch, "acceptance": [{"cmd": ["node", "--test", "tests/business.test.js"],
                                                    "pass_criteria": "x", "from_criterion": "F1"}]},
            ]:
                bad = await client.post(url, headers={"X-Actor": "owner"},
                    json={**base, "selected_gap_tasks": ["BUSINESS"], "patches": [core_patch, bad_patch]})
                assert bad.status_code == 422, bad.text
            stale = {**business_patch, "expected_card_hash": "0" * 64}
            stale_res = await client.post(url, headers={"X-Actor": "owner"},
                json={**base, "selected_gap_tasks": ["BUSINESS"], "patches": [core_patch, stale]})
            assert stale_res.status_code == 422, stale_res.text
            # A pending card that has already started cannot be added.
            run.tasks["BUSINESS"]["attempt_history"] = [{"attempt_id": "started"}]
            started = await client.post(url, headers={"X-Actor": "owner"},
                json={**base, "selected_gap_tasks": ["BUSINESS"], "patches": [core_patch, business_patch]})
            assert started.status_code == 422, started.text
            run.tasks["BUSINESS"]["attempt_history"] = []
            assert run.artifacts["plan"] == original
            original_by_code = {card["code"]: card for card in original["tasks"]}
            assert run.tasks["CORE"]["card"] == original_by_code["CORE"]
            assert run.tasks["BUSINESS"]["card"] == original_by_code["BUSINESS"]
            assert not run.artifacts.get("workflow_candidates")
            # Explicitly selecting both same-class gaps creates one reviewable combined candidate.
            combined = await client.post(url, headers={"X-Actor": "owner"},
                json={**base, "selected_gap_tasks": ["BUSINESS"], "patches": [core_patch, business_patch]})
            assert combined.status_code == 201, combined.text
            assert combined.json()["adopted"] is False and combined.json()["executed"] is False
            assert {item["task_code"] for item in combined.json()["changes"]} == {"CORE", "BUSINESS"}
            assert run.artifacts["plan"] == original
            pending_preview = await service.preview(pid)
            assert len(pending_preview["plan_changes"]) == 2
            gate_info = pending_preview["candidate"]
            assert gate_info["status"] == "pending"
            gate = next(g for g in run.gates if g["id"] == gate_info["gate_id"])
            assert set(gate["payload"]["revision_tasks"]) == {"CORE", "BUSINESS"}
            # Rejecting the whole candidate leaves all cards and the live PLAN unchanged.
            rejected_candidate = await bench.resolve_gate(run, gate["id"], "reject", {"reason": "重新选择"}, expected_revision=run.revision)
            assert rejected_candidate["status"] == "rejected"
            assert run.tasks["CORE"]["card"]["description"] == original_by_code["CORE"]["description"]
            assert run.tasks["BUSINESS"]["card"]["description"] == original_by_code["BUSINESS"]["description"]
            assert any(c.get("status") == "rejected" for c in run.artifacts["workflow_candidates"].values())
            # The owner can submit a corrected explicit proposal through the decision endpoint.
            current_problem = await service.get(pid)
            decision = await client.post(f"/api/problems/{pid}/decisions", headers={"X-Actor": "owner"}, json={
                "decision": "approve", "reason": "人工核对并提交修正后的两项修订",
                "expected_revision": current_problem["problem"]["revision"],
                "task_revision_patches": [core_patch, business_patch],
                "selected_gap_tasks": ["BUSINESS"],
            })
            assert decision.status_code == 201, decision.text
            corrected = (await service.preview(pid))["candidate"]
            assert corrected["status"] == "pending"
            assert len((await service.preview(pid))["plan_changes"]) == 2
            adopted = await bench.resolve_gate(run, corrected["gate_id"], "approve", {"reason": "确认两项差异"},
                                                expected_revision=run.revision)
            assert adopted["status"] == "adopted"
        assert run.tasks["CORE"]["card"]["description"] == core_patch["description"]
        assert run.tasks["CORE"]["card"]["acceptance"] == original_by_code["CORE"]["acceptance"]
        assert "tests/core.test.js" in run.tasks["CORE"]["card"]["write_set"]
        assert run.tasks["CORE"]["tokens_used"] == 55
        assert run.tasks["CORE"]["attempt_history"] == [{"attempt_id": "core-old"}]
        assert run.tasks["BUSINESS"]["card"]["description"] == business_patch["description"]
        assert run.tasks["BUSINESS"]["card"]["acceptance"] == original_by_code["BUSINESS"]["acceptance"]
        assert "tests/business.test.js" in run.tasks["BUSINESS"]["card"]["write_set"]
        assert run.tasks["BUSINESS"]["state"] == "pending"
        adopted_by_code = {card["code"]: card for card in run.artifacts["plan"]["tasks"]}
        assert set(adopted_by_code) == set(original_by_code)
        for code in set(original_by_code) - {"CORE", "BUSINESS"}:
            assert adopted_by_code[code] == original_by_code[code]
        for code in {"CORE", "BUSINESS"}:
            for unchanged_key in ("title", "outputs", "budget", "points", "priority", "depends_on", "acceptance"):
                assert adopted_by_code[code][unchanged_key] == original_by_code[code][unchanged_key]
        from app.schemas.docs import TaskGraph
        assert bench._check_plan_doc(run, TaskGraph.model_validate(run.artifacts["plan"])) == []
        assert not bench.automation.tasks
    finally:
        await bench.close()


@pytest.mark.parametrize("path", ["../escape.test.js", "src/another.js", "tests/*", "tests/../outside.js", ".git/config"])
def test_local_proposal_cannot_grant_arbitrary_writes(tmp_path, path):
    from types import SimpleNamespace
    card = recovery_graph().tasks[0]
    bench = SimpleNamespace(_whitelist=lambda: ["node"], _forbidden=lambda: [])
    with pytest.raises(ValueError):
        revise_card(bench, card, TaskRevisionPatch(task_code=card.code, expected_card_hash=hash_artifact(card.model_dump()), write_set=[*card.write_set, path]))


async def test_tool_reports_capability_and_stops_on_proposal_without_granting_it(tmp_path):
    requests = []
    tools = TaskToolset(tmp_path, ["src/model.js"], whitelist=["node --test"], timeout=5, env_allow=["PATH"], truncate=1000, request_revision=requests.append)
    denied = await tools.execute("run_command", {"cmd": ["node", "-e", "console.log(1);"]})
    assert denied["error_category"] == "command_policy_denied"
    assert denied["allowed_commands"] == ["node --test"]
    with pytest.raises(TaskRevisionRequested):
        await tools.execute("request_task_revision", {"reason": "need assertions", "description": "contract", "test_file": "tests/model.test.js"})
    assert len(requests) == 1
    blocked = await tools.execute("write_file", {"path": "tests/model.test.js", "content": "must not be written"})
    assert blocked["error_category"] == "write_scope_denied"
    assert not (tmp_path / "tests/model.test.js").exists()


@pytest.mark.parametrize("test_file", ["tests/storage.test.js", "tests/test_storage.py"])
@pytest.mark.parametrize("human_note", ["", "已核对真实业务测试"])
async def test_execution_agent_proposal_becomes_reviewable_candidate_without_model_replanning(tmp_path, test_file, human_note):
    from app.schemas.common import AcceptanceCheck
    provider = ScriptedProvider([])
    bench = Workbench(Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path,
                      execution_policy=ExecutionPolicy(local_execution_authorized=True), project_auto_push=False)
    try:
        run = bench.create_run(bench.create_project("agent proposal")["id"], "accounting")
        graph, _ = repair_plan_dependencies(recovery_graph(), recovery_design())
        for card in graph.tasks:
            card.acceptance = [AcceptanceCheck(cmd=["node", "--check", card.outputs[0]], pass_criteria="syntax passes", from_criterion="F1")]
        run.artifacts.update(plan=graph.model_dump(), design=recovery_design().model_dump(), spec=SpecDoc(features=[{
            "code": "F1", "kind": "功能", "title": "accounting", "acceptance": ["works"], "sources": ["S1"], "priority": "P0",
        }]).model_dump())
        for key in ("SPEC", "DESIGN", "PLAN"):
            bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
        bench._materialize_tasks(run)
        original = copy.deepcopy(run.artifacts["plan"])
        provider.queue.clear()
        provider.queue.append({"tool_calls": [{"name": "request_task_revision", "arguments": {
            "reason": "missing behavioral test file scope", "description": "导入 src/storage.js，验证真实存储行为与边界",
            "test_file": test_file,
        }}, {"name": "write_file", "arguments": {"path": test_file, "content": "must not run"}}]})
        await bench.execute_task(run, "CORE")
        task = run.tasks["CORE"]
        assert task["state"] == "needs_human"
        assert run.artifacts["plan"] == original
        assert not (bench.run_directory(run) / "wt/CORE" / test_file).exists()
        service = ReworkService(bench)
        problem = (await service.list_for_run(run.id))["items"][0]
        legacy_gate = run.gates[-1]
        with pytest.raises(Exception, match="局部修订候选"):
            await bench.resolve_gate(run, legacy_gate["id"], "approve", {})
        assert legacy_gate["status"] == "pending"
        preview = await service.preview(problem["problem_id"])
        assert preview["plan"]["route"] == "plan_rework"
        assert {diff["field"] for diff in preview["plan_changes"][0]["field_changes"]} == {"description", "write_set", "acceptance"}
        assert not preview["candidate"]
        assert not provider.queue  # No planner calls: the bounded Agent draft is used.
        agent_reason = "CORE：" + preview["plan_changes"][0]["reason"]
        assert agent_reason == "CORE：missing behavioral test file scope"
        app = create_app()
        app.state.workbench = bench
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            url = f"/api/problems/{problem['problem_id']}/decisions"
            combined_reason = "Agent 修订理由：\n" + agent_reason + ("\n\n人工备注：\n" + human_note if human_note else "")
            payload = {"decision": "approve", "reason": combined_reason, "expected_revision": problem["revision"]}
            bot = await client.post(url, headers={"X-Bot-Id": "planner"}, json=payload)
            assert bot.status_code == 403
            stale = await client.post(url, headers={"X-Actor": "owner"}, json={**payload, "expected_revision": -1})
            assert stale.status_code == 409
            if not human_note:
                original_request = copy.deepcopy(task["revision_request"])
                task["revision_request"]["patch"]["expected_card_hash"] = "0" * 64
                assert not (await service.preview(problem["problem_id"]))["plan_changes"]
                invalid = await client.post(url, headers={"X-Actor": "owner"}, json=payload)
                assert invalid.status_code == 422, invalid.text
                assert not run.artifacts.get("rework_candidate_links")
                task["revision_request"] = original_request
            result = await client.post(url, headers={"X-Actor": "owner"}, json=payload)
            assert result.status_code == 201, result.text
        detail = await service.get(problem["problem_id"])
        recorded_reason = detail["decisions"][-1]["reason"]
        assert recorded_reason.startswith("Agent 修订理由：\nCORE：missing behavioral test file scope")
        assert ("人工备注：\n" + human_note in recorded_reason) if human_note else ("人工备注" not in recorded_reason)
        preview = await service.preview(problem["problem_id"])
        assert preview["candidate"]["status"] == "pending"
        assert run.artifacts["plan"] == original
        assert not bench.automation.tasks
        gate = preview["candidate"]
        await bench.resolve_gate(run, gate["gate_id"], "approve", {"reason": "diff approved"}, expected_revision=run.revision)
        assert test_file in task["card"]["write_set"]
        command = task["card"]["acceptance"][-1]["cmd"]
        assert command == (["python", "-m", "pytest", test_file] if test_file.endswith(".py") else ["node", "--test", test_file])
        assert not task.get("revision_request")
        assert task["revision_request_history"][-1]["candidate_id"] == gate["candidate_id"]
        assert len(task["attempt_history"]) == 1
        assert task["state"] == "needs_human"  # Adoption never starts task execution.
    finally:
        await bench.close()


@pytest.mark.parametrize("changed_other_baseline,wrong_parent,expected", [(False, False, True), (True, False, False), (False, True, False)])
def test_prior_timeout_confirmation_survives_only_related_plan_revision(changed_other_baseline, wrong_parent, expected):
    from types import SimpleNamespace

    from app.workflow.rework.failures import _confirmed_timeout

    original = {"SPEC": "s", "DESIGN": "d", "PLAN": "original"}
    prior = {**original, "PLAN": "prior-revision"}
    current = {**prior, "PLAN": "new-revision"}
    if changed_other_baseline:
        current["SPEC"] = "changed"
    problem = SimpleNamespace(problem_id="timeout", latest_decision_id="owner-decision", workflow_state="fixing",
                              signature="automatic-session:executing_tasks:TimeoutError:original", baseline_hashes=original)
    run = SimpleNamespace(approved_baseline_hashes=current, provenance={"mode": "local"}, artifacts={
        "recovery_session": {"problem_ids": ["timeout"], "baseline_hashes": prior},
        "workflow_candidates": {"c": {"mode": "task_revision", "status": "adopted", "hashes": {"PLAN": current["PLAN"]},
                                      "parent_approved_baseline_hashes": {} if wrong_parent else prior}},
    })
    assert _confirmed_timeout(problem, run, False) is expected

@pytest.mark.parametrize("case,expected", [
    ("approved_lineage", True),
    ("unadopted_candidate", False),
    ("other_baseline_changed", False),
    ("broken_chain", False),
    ("forged_record_hash", False),
    ("cross_run_record", False),
])
def test_environment_plan_timeout_evidence_accepts_only_approved_plan_lineage(
    tmp_path, monkeypatch, case, expected,
):
    import hashlib
    import json
    import uuid
    from types import SimpleNamespace

    from app.execution.baseline import hash_artifact
    from app.workspace.execution_environment import ENVIRONMENT_PLAN_TIMEOUT_SECONDS

    from app.workflow.rework import failures

    old_plan = {"tasks": [{"code": "T1", "description": "old"}], "capacity": 20}
    new_plan = {"tasks": [{"code": "T1", "description": "revised"}], "capacity": 20}
    old_hash, new_hash = hash_artifact(old_plan), hash_artifact(new_plan)
    source = {"SPEC": "s" * 64, "DESIGN": "d" * 64, "PLAN": old_hash}
    current = {**source, "PLAN": new_hash}
    if case == "other_baseline_changed":
        current["SPEC"] = "x" * 64
    candidate = {
        "mode": "task_revision", "status": "pending" if case == "unadopted_candidate" else "adopted",
        "changed_keys": ["PLAN"], "hashes": {"PLAN": new_hash},
        "parent_approved_baseline_hashes": {} if case == "broken_chain" else source,
        "documents": {"plan": new_plan}, "affected": ["T1"],
    }
    record_run_id = "other-run" if case == "cross_run_record" else "run-1"
    frozen = tmp_path / "evidence" / "failures"
    frozen.mkdir(parents=True)
    digest_name_hash = old_hash
    record = {
        "schema_version": 1, "run_id": record_run_id, "project_id": "project-1",
        "plan_hash": old_hash, "baseline_hashes": source,
        "phase": "preparing_environment", "error_type": "LocalRunError",
        "failure_kind": "environment_plan_timeout",
        "recorded_by": "platform-environment-planner", "stage": "environment_planning",
        "workspace": "runs/run-1/repo", "timeout_s": float(ENVIRONMENT_PLAN_TIMEOUT_SECONDS),
        "failure_id": str(uuid.uuid4()),
    }
    raw = json.dumps(record, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if case == "forged_record_hash":
        digest = "f" * 64
    path = frozen / f"environment-plan-timeout-{digest}.json"
    path.write_text(raw, encoding="utf-8")
    problem = SimpleNamespace(
        kind="unknown", problem_id="p1", latest_decision_id="decision-1",
        workflow_state="fixing", latest_execution_id="",
        signature=f"automatic-session:preparing_environment:LocalRunError:{old_hash}",
        baseline_hashes=source,
        source_refs=[SimpleNamespace(kind="check", id="automation:preparing_environment")],
        evidence_refs=[str(path)],
    )
    run = SimpleNamespace(
        id="run-1", project_id="project-1", approved_baseline_hashes=current,
        provenance={"mode": "local"},
        artifacts={
            "plan": new_plan, "plan_old": old_plan,
            "workflow_candidates": {"c1": candidate},
            "recovery_session": {
                "problem_ids": ["p1"], "baseline_hashes": source,
                "resume_checks": {"p1": True},
            },
        },
    )
    bench = SimpleNamespace(run_directory=lambda _run: tmp_path, data_dir=tmp_path)
    monkeypatch.setattr(failures, "_plan_timeout_event_binding", lambda *a, **k: (1, {}, 10.0))
    monkeypatch.setattr(failures, "_plan_timeout_new_event_binding", lambda *a, **k: True)
    assert failures._environment_plan_timeout_evidence(bench, run, problem) is expected


@pytest.mark.parametrize("mode", ["input", "provider"])
async def test_agent_can_propose_scoped_followup_without_human_authorship(tmp_path, mode):
    from app.agents.runtime import render_prompt
    from app.schemas.common import AcceptanceCheck
    from app.settings import validate_config

    validate_config()
    for role in ("coder", "tester"):
        prompt = render_prompt(load_roles().roles[role], {"provider_outputs": [{"task": "CORE"}]})
        assert "CORE" in prompt[-1]["content"]
    provider = ScriptedProvider([])
    bench = Workbench(Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path,
                      execution_policy=ExecutionPolicy(local_execution_authorized=True), project_auto_push=False)
    try:
        run = bench.create_run(bench.create_project("agent followup")["id"], "example")
        graph, _ = repair_plan_dependencies(recovery_graph(), recovery_design())
        for card in graph.tasks:
            card.acceptance = [AcceptanceCheck(cmd=["node", "--check", card.outputs[0]], pass_criteria="syntax", from_criterion="F1")]
        graph.tasks[1].sources.append("C2")
        graph.tasks[1].inputs.append("src/storage.js")
        design = recovery_design().model_dump()
        design["interfaces"] = [dict(code="C2", provider="M1", consumers=["M3"])]
        run.artifacts.update(plan=graph.model_dump(), design=design, spec=SpecDoc(features=[{
            "code": "F1", "kind": "功能", "title": "restore", "acceptance": ["works"], "sources": ["S1"], "priority": "P0",
        }]).model_dump())
        for key in ("SPEC", "DESIGN", "PLAN"):
            bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
        bench._materialize_tasks(run)
        run.tasks["CORE"]["state"] = "done"
        bench._refresh_ready(run)
        args = {"reason": "missing input or contract", "description": "consume the real provider", "test_file": "tests/consumer.test.js"}
        if mode == "provider":
            args["provider_repair"] = {"interface": "C2", "path": "src/storage.js",
                                       "test_file": "tests/storage.test.js", "description": "restore all records with validation"}
        else:
            args["input_file"] = "src/storage.js"
        provider.queue.clear()
        provider.queue.append({"tool_calls": [{"name": "request_task_revision", "arguments": args}]})
        await bench.execute_task(run, "BUSINESS")
        assert run.tasks["BUSINESS"]["state"] == "needs_human"
        problem_id = run.gates[-1]["payload"]["problem_id"]
        preview = await ReworkService(bench).preview(problem_id)
        changes = preview["plan_changes"]
        assert changes[-1]["task_code"] == "BUSINESS"
        if mode == "provider":
            assert changes[0]["task_code"] == "CORE-R1"
            assert changes[-1]["added"] == ["CORE-R1"]
        else:
            assert any(f["field"] == "write_set" and "src/storage.js" in f["after"] for f in changes[0]["field_changes"])
        assert not preview["candidate"] and "CORE-R1" not in run.tasks
        assert "src/storage.js" not in run.tasks["BUSINESS"]["card"]["write_set"]
        assert not bench.automation.tasks
    finally:
        await bench.close()
