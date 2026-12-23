from __future__ import annotations

import pytest

from pathlib import Path
from types import SimpleNamespace

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.rework.review_gate import bind_review_policy, policy_enabled
from app.workspace.gitops import commit, head_sha

CMD = ["python", "-m", "pytest", "-q", "tests/test_calc.py"]


class _Provider(ScriptedProvider):
    def __init__(self) -> None:
        super().__init__()
        self.review_calls = 0

    def next_item(self, slot, messages, **kwargs):
        item = super().next_item(slot, messages, **kwargs)
        if isinstance(item, dict) and "verdict" in item:
            self.review_calls += 1
        return item


def _card() -> TaskCard:
    return TaskCard(
        code="T-01", title="calc", kind="impl", module="M1", sources=["F1"],
        description="calc contract", write_set=["src/calc.py", "tests/test_calc.py"],
        outputs=["src/calc.py"], depends_on=[], points=1, priority="P0", role="coder",
        acceptance=[AcceptanceCheck(cmd=CMD, pass_criteria="tests pass", from_criterion="F1")],
    )


async def _env(tmp_path: Path, *, enabled: bool = True):
    provider = _Provider()
    bench = Workbench(
        Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
        project_auto_push=False,
    )
    project = bench.create_project("phase6a8-review")
    run = bench.create_run(project["id"], "review repair", review_repair_enabled=enabled)
    card = _card()
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    bench._materialize_tasks(run)
    repo = bench._ensure_run_repo(run)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8"
    )
    commit(repo, "seed")
    return SimpleNamespace(bench=bench, run=run, provider=provider, repo=repo, card=card)


def _ledger(reviewed_commit: str = "", status: str = "open") -> dict:
    return {
        "schema_version": 1,
        "task_code": "T-01",
        "findings": [
            {
                "finding_id": "fnd-open-1",
                "status": status,
                "disposition": "reproducible_violation",
                "verification_status": "verified",
                "blocking": True,
                "kind": "缺陷",
                "text": "non-object JSON must return 400 JSON",
                "contract_ref": "F1",
                "relative_path": "src/calc.py",
                "expected": "400 JSON",
                "actual": "500 HTML",
                "evidence_items": [],
                "evidence_refs": [],
                "first_seen_round": 1,
                "last_seen_round": 1,
                "history": [],
            }
        ],
        "last_review_round": 1,
        "last_reviewed_commit": reviewed_commit,
        "candidate_commit": reviewed_commit,
    }


async def test_default_off_does_not_expose_worklist_and_enabled_does(tmp_path):
    env = await _env(tmp_path, enabled=False)
    try:
        run = env.run
        task = run.tasks["T-01"]
        task["review_ledger"] = _ledger(head_sha(env.repo))
        assert policy_enabled(run) is False
        visible = env.bench._task_visible_inputs(run, "T-01", env.card, task)
        assert "review_worklist" not in visible
        bind_review_policy(run, True)
        visible = env.bench._task_visible_inputs(run, "T-01", env.card, task)
        assert visible["review_worklist"][0]["finding_id"] == "fnd-open-1"
        assert visible["review_worklist"][0]["status"] == "open"
    finally:
        await env.bench.close()


async def test_zero_diff_with_open_finding_blocks_merge_without_reviewer(tmp_path):
    env = await _env(tmp_path, enabled=True)
    try:
        run = env.run
        task = run.tasks["T-01"]
        base = head_sha(env.repo)
        task["review_ledger"] = _ledger(base)
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/calc.py", "content": "def add(a, b):\n    return a + b\n",
            }}]},
            {"done": True, "summary": "tested", "files": ["src/calc.py"], "issue_results": []},
        ]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] != "done"
        assert env.provider.review_calls == 0
        assert task["state"] != "accepted"
        assert head_sha(env.repo) == base
        assert task["last_error"]
    finally:
        await env.bench.close()


async def test_invalid_or_misbound_policy_never_falls_back_to_old_merge(tmp_path):
    env = await _env(tmp_path, enabled=True)
    try:
        run = env.run
        task = run.tasks["T-01"]
        base = head_sha(env.repo)
        run.artifacts["review_repair_policy"] = {
            "schema": 1, "enabled": False, "policy_version": "review-repair-v1",
            "bound_run_id": "another-run",
        }
        task["review_ledger"] = _ledger(base)
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/calc.py", "content": "def add(a, b):\n    return a + b\n",
            }}]},
            {"done": True, "summary": "done", "files": ["src/calc.py"]},
        ]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] != "done"
        assert head_sha(env.repo) == base
        assert "策略" in str(task.get("last_error") or "") or "policy" in str(task.get("last_error") or "").lower()
        assert task.get("review_ledger", {}).get("findings")
    finally:
        await env.bench.close()


async def test_rollback_with_open_finding_cannot_silently_merge(tmp_path):
    env = await _env(tmp_path, enabled=True)
    try:
        run = env.run
        task = run.tasks["T-01"]
        base = head_sha(env.repo)
        task["review_ledger"] = _ledger(base)
        bind_review_policy(run, False)  # explicit rollback/disable
        assert policy_enabled(run) is False
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/calc.py", "content": "def add(a, b):\n    return a + b\n",
            }}]},
            {"done": True, "summary": "done", "files": ["src/calc.py"]},
        ]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] != "done"
        assert env.provider.review_calls == 0
        assert head_sha(env.repo) == base
        assert task["review_ledger"]["findings"][0]["status"] == "open"
    finally:
        await env.bench.close()


async def test_runtime_evidence_ledger_pre_post_gates_and_merge_full_flow(tmp_path):
    """Scripted model response goes through real runtime, real evidence and gates."""
    import hashlib

    from app.workflow.rework.review_checks import authorized_acceptance_checks
    from app.workspace.projects import checked_git

    env = await _env(tmp_path, enabled=True)
    try:
        run = env.run
        task = run.tasks["T-01"]
        base = head_sha(env.repo)
        task["review_ledger"] = _ledger(base)
        card = env.card
        approved = authorized_acceptance_checks(card)["T-01:acceptance:0"]
        fixed_content = "def add(a, b):\n    return a + b  # fixed per review\n"
        provider = env.provider
        original_next = provider.next_item

        def next_item(slot, messages, **kwargs):
            item = original_next(slot, messages, **kwargs)
            if isinstance(item, dict) and item.get("verdict") == "pass":
                branch_head = checked_git(env.repo, "rev-parse", f"run/{run.id}/task/T-01")
                span_hash = hashlib.sha256(fixed_content.splitlines()[1].encode()).hexdigest()
                item = dict(item)
                item["finding_decisions"] = [{
                    "finding_id": "fnd-open-1", "action": "resolved",
                    "summary": "fixed and tested",
                    "evidence_items": [
                        {"kind": "candidate_span", "relative_path": "src/calc.py",
                         "start_line": 2, "end_line": 2, "excerpt_sha256": span_hash,
                         "candidate_commit": branch_head},
                        {"kind": "command_result", "check_id": "T-01:acceptance:0",
                         "check_digest": approved["check_digest"], "candidate_commit": branch_head,
                         "result_id": "T-01:acceptance:0", "result_class": "pass"},
                    ],
                }]
            return item

        provider.next_item = next_item  # type: ignore[method-assign]
        provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/calc.py", "content": fixed_content,
            }}]},
            {"done": True, "summary": "fixed", "files": ["src/calc.py"],
             "issue_results": [{"finding_id": "fnd-open-1", "resolution": "fixed",
                                "summary": "fixed", "files": ["src/calc.py"]}]},
            {"verdict": "pass", "issues": [], "summary": "verified fix"},
        ]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        assert env.provider.review_calls == 1
        assert task["review_ledger"]["findings"][0]["status"] == "resolved"
        assert task["review_ledger"]["findings"][0]["resolution"] == "verified"
        assert head_sha(env.repo) != base
    finally:
        await env.bench.close()


async def test_retry2_zero_write_with_complete_issue_results_reaches_no_reviewer(tmp_path):
    env = await _env(tmp_path, enabled=True)
    try:
        run = env.run
        task = run.tasks["T-01"]
        base = head_sha(env.repo)
        ledger = _ledger(base)
        ledger["findings"].append({
            "finding_id": "fnd-open-2", "status": "open", "disposition": "needs_evidence",
            "blocking": True, "text": "second legacy finding", "contract_ref": "未知",
            "relative_path": "未知", "expected": "未知", "actual": "未知",
        })
        task["review_ledger"] = ledger
        run.limits["orchestrator"]["max_repair_rounds"] = 1
        task["repair_rounds"] = 0
        env.provider.queue = [
            {"done": True, "summary": "no writes done", "files": ["src/calc.py"],
             "issue_results": [
                 {"finding_id": "fnd-open-1", "resolution": "fixed", "summary": "x"},
                 {"finding_id": "fnd-open-2", "resolution": "fixed", "summary": "y"},
             ]},
        ]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] != "done"
        assert env.provider.review_calls == 0
        assert head_sha(env.repo) == base
        assert "no_progress" in str(task.get("last_error") or "") or "零改动" in str(task.get("last_error") or "")
        assert task["review_ledger"]["findings"][0]["status"] == "open"
    finally:
        await env.bench.close()


async def test_retry2_model_input_contains_11_items_blockers_first_and_itemized_requirement(tmp_path):
    import json
    from app.agents.runtime import render_prompt
    env = await _env(tmp_path, enabled=True)
    try:
        run = env.run
        task = run.tasks["T-01"]
        findings = []
        for i in range(11):
            findings.append({
                "finding_id": f"fnd-{i}", "status": "open", "disposition": "needs_evidence",
                "blocking": i >= 3, "text": f"legacy issue {i}", "contract_ref": "未知",
                "relative_path": "未知", "expected": "未知", "actual": "未知",
            })
        task["review_ledger"] = {"schema_version": 1, "task_code": "T-01", "findings": findings}
        visible = env.bench._task_visible_inputs(run, "T-01", env.card, task)
        worklist = visible["review_worklist"]
        assert len(worklist) == 11
        assert [x["blocking"] for x in worklist[:8]] == [True] * 8
        assert all(x["contract_ref"] == "未知" and x["location"] == "未知" for x in worklist)
        messages = render_prompt(env.bench.registry.get("coder"), visible)
        blob = json.dumps(messages, ensure_ascii=False)
        assert all(f"fnd-{i}" in blob for i in range(11))
        assert "原地逐项修复" in blob or "逐项处理" in blob
        assert "issue_results" in blob
    finally:
        await env.bench.close()


async def _checkpoint_crash_env(tmp_path, monkeypatch, *, budget: bool = False, no_business_merge: bool = False):
    """Run real Workbench through Coder/acceptance, crash before Reviewer request."""
    import hashlib
    from app.services import runtime as runtime_module
    from app.workflow.rework.review_checks import authorized_acceptance_checks
    from app.workflow.rework.review_checkpoint import load_review_checkpoint
    from app.workspace.projects import checked_git

    env = await _env(tmp_path, enabled=True)
    run, task = env.run, env.tasks["T-01"] if hasattr(env, "tasks") else env.run.tasks["T-01"]
    if budget:
        _enable_review_budget(run, task)
    if no_business_merge:
        run.artifacts["review_repair_policy"]["no_business_merge"] = True
    base = head_sha(env.repo)
    task["review_ledger"] = _ledger(base)
    card = env.card
    approved = authorized_acceptance_checks(card)["T-01:acceptance:0"]
    fixed_content = "def add(a, b):\n    return a + b  # fixed per review\n"
    provider = env.provider
    original_next = provider.next_item
    def next_item(slot, messages, **kwargs):
        item = original_next(slot, messages, **kwargs)
        if isinstance(item, dict) and item.get("verdict") == "pass":
            branch_head = checked_git(env.repo, "rev-parse", f"run/{run.id}/task/T-01")
            span_hash = hashlib.sha256(fixed_content.splitlines()[1].encode()).hexdigest()
            item = dict(item)
            item["finding_decisions"] = [{
                "finding_id": "fnd-open-1", "action": "resolved", "summary": "fixed",
                "evidence_items": [
                    {"kind": "candidate_span", "relative_path": "src/calc.py", "start_line": 2,
                     "end_line": 2, "excerpt_sha256": span_hash, "candidate_commit": branch_head},
                    {"kind": "command_result", "check_id": "T-01:acceptance:0",
                     "check_digest": approved["check_digest"], "candidate_commit": branch_head,
                     "result_id": "T-01:acceptance:0", "result_class": "pass"},
                ],
            }]
        return item
    provider.next_item = next_item  # type: ignore[method-assign]
    provider.queue = [
        {"tool_calls": [{"name": "write_file", "arguments": {"path": "src/calc.py", "content": fixed_content}}]},
        {"done": True, "summary": "fixed", "files": ["src/calc.py"],
         "issue_results": [{"finding_id": "fnd-open-1", "resolution": "fixed", "summary": "fixed", "files": ["src/calc.py"]}]},
    ]
    original_call = runtime_module.call_agent
    class Crash(BaseException):
        pass
    async def crash(name, *args, **kwargs):
        if name == "code_reviewer":
            raise Crash("simulated crash before reviewer request")
        return await original_call(name, *args, **kwargs)
    monkeypatch.setattr(runtime_module, "call_agent", crash)
    try:
        try:
            await env.bench.execute_task(run, "T-01")
        except Crash:
            pass
        else:
            raise AssertionError("expected simulated crash")
    finally:
        monkeypatch.setattr(runtime_module, "call_agent", original_call)
    cp_id = task.get("review_checkpoint_id")
    assert cp_id
    cp = load_review_checkpoint(env.bench.run_directory(run), "T-01", cp_id)
    assert cp["phase"] == "review_requested"
    assert len(provider.calls) == 2  # two Coder calls only
    return env, cp_id, fixed_content


async def test_prepared_checkpoint_resume_no_coder_rerun_and_reviewer_once(tmp_path, monkeypatch):
    env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        env.provider.queue = [{"verdict": "pass", "issues": [], "summary": "verified fix"}]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        assert len(env.provider.calls) == 3  # 2 Coder before crash + 1 Reviewer, no Coder rerun
        assert task["review_checkpoint_phase"] == "gates_completed"
        assert task["review_ledger"]["findings"][0]["status"] == "resolved"
        from app.workflow.rework.review_checkpoint import load_reviewer_attempts
        attempts = load_reviewer_attempts(env.bench.run_directory(run), "T-01", cp_id)
        assert len(attempts) == 1 and attempts[0]["status"] == "completed" and attempts[0]["request_id"]
    finally:
        await env.bench.close()


async def test_review_requested_inflight_unknown_stops_without_resend_or_coder(tmp_path, monkeypatch):
    env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        from app.workflow.rework.review_checkpoint import store_reviewer_attempt
        store_reviewer_attempt(env.bench.run_directory(run), "T-01", cp_id,
                               attempt_no=1, kind="initial", request_id="req-inflight",
                               status="requested")
        response = await env.bench.execute_task(run, "T-01")
        assert response["state"] == "needs_human"
        assert len(env.provider.calls) == 2  # no Coder rerun and no Reviewer resend
        assert task["state"] == "needs_human"
    finally:
        await env.bench.close()


async def test_reviewer_completed_replay_zero_model_calls_to_gate_merge(tmp_path, monkeypatch):
    env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch)
    try:
        import hashlib
        from app.workflow.rework.review_checks import authorized_acceptance_checks
        from app.workflow.rework.review_checkpoint import (
            advance_checkpoint, load_review_checkpoint, store_controlled_json,
        )
        from app.workspace.projects import checked_git
        run, task = env.run, env.run.tasks["T-01"]
        cp = load_review_checkpoint(env.bench.run_directory(run), "T-01", cp_id)
        branch_head = checked_git(env.repo, "rev-parse", f"run/{run.id}/task/T-01")
        approved = authorized_acceptance_checks(env.card)["T-01:acceptance:0"]
        # Find the modified line from current worktree
        wt = env.bench.run_directory(run) / "wt" / "T-01"
        lines = (wt / "src/calc.py").read_text().splitlines()
        span_hash = hashlib.sha256(lines[1].encode()).hexdigest()
        response = {"verdict": "pass", "issues": [], "summary": "stored pass", "finding_decisions": [{
            "finding_id": "fnd-open-1", "action": "resolved", "summary": "fixed",
            "evidence_items": [
                {"kind": "candidate_span", "relative_path": "src/calc.py", "start_line": 2,
                 "end_line": 2, "excerpt_sha256": span_hash, "candidate_commit": branch_head},
                {"kind": "command_result", "check_id": "T-01:acceptance:0",
                 "check_digest": approved["check_digest"], "candidate_commit": branch_head,
                 "result_id": "T-01:acceptance:0", "result_class": "pass"},
            ],
        }]}
        store_controlled_json(env.bench.run_directory(run), "T-01", cp_id, "reviewer-response", response)
        advance_checkpoint(env.bench.run_directory(run), cp, expected_phase="review_requested",
                           next_phase="reviewer_completed")
        before_calls = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        assert len(env.provider.calls) == before_calls  # zero model calls
        assert task["review_ledger"]["findings"][0]["status"] == "resolved"
    finally:
        await env.bench.close()


async def test_attempt_persistence_failure_before_send_blocks_request(tmp_path, monkeypatch):
    from app.workflow.rework import review_checkpoint as cp_module
    from app.workflow.rework.review_checkpoint import CheckpointError
    env = await _env(tmp_path, enabled=True)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        base = head_sha(env.repo)
        task["review_ledger"] = _ledger(base)
        fixed_content = "def add(a, b):\n    return a + b  # fixed\n"
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {"path": "src/calc.py", "content": fixed_content}}]},
            {"done": True, "summary": "fixed", "files": ["src/calc.py"],
             "issue_results": [{"finding_id": "fnd-open-1", "resolution": "fixed", "summary": "fixed"}]},
            {"verdict": "pass", "issues": [], "summary": "should not be called"},
        ]
        calls = {"persist": 0}
        def fail_persist(*args, **kwargs):
            calls["persist"] += 1
            raise CheckpointError("disk_write_failed")
        monkeypatch.setattr(cp_module, "store_reviewer_attempt", fail_persist)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human"
        # Coder called twice; reviewer provider call must never occur after pre-send persistence failure.
        assert len(env.provider.calls) == 2
        assert task["state"] == "needs_human"
        assert calls["persist"] >= 1
    finally:
        await env.bench.close()


async def test_real_workbench_reviewer_format_retry_attempts_and_budget_ledger(tmp_path):
    import hashlib, json
    from app.workflow.rework.review_checks import authorized_acceptance_checks
    from app.workflow.rework.review_checkpoint import load_reviewer_attempts
    from app.workspace.projects import checked_git

    env = await _env(tmp_path, enabled=True)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        base = head_sha(env.repo)
        task["review_ledger"] = _ledger(base)
        task["card"]["points"] = 8
        policy = run.artifacts["review_repair_policy"]
        policy["budget"] = {
            "schema": 1, "policy_version": "review-repair-v2", "bound_run_id": run.id,
            "enabled": True, "total_requests": 10, "reviewer_reserved_requests": 2,
            "reviewer_reserved_tokens": 8_000_000, "coder_max_requests": 5,
            "reviewer_max_attempts": 2, "reviewer_max_response_bytes": 524288,
        }
        fixed_content = "def add(a, b):\n    return a + b  # retry fix\n"
        card = env.card
        approved = authorized_acceptance_checks(card)["T-01:acceptance:0"]
        provider = env.provider
        original_next = provider.next_item
        def next_item(slot, messages, **kwargs):
            item = original_next(slot, messages, **kwargs)
            if isinstance(item, dict) and item.get("verdict") == "pass":
                branch_head = checked_git(env.repo, "rev-parse", f"run/{run.id}/task/T-01")
                span_hash = hashlib.sha256(fixed_content.splitlines()[1].encode()).hexdigest()
                item = dict(item)
                item["finding_decisions"] = [{
                    "finding_id": "fnd-open-1", "action": "resolved", "summary": "fixed",
                    "evidence_items": [
                        {"kind": "candidate_span", "relative_path": "src/calc.py", "start_line": 2,
                         "end_line": 2, "excerpt_sha256": span_hash, "candidate_commit": branch_head},
                        {"kind": "command_result", "check_id": "T-01:acceptance:0",
                         "check_digest": approved["check_digest"], "candidate_commit": branch_head,
                         "result_id": "T-01:acceptance:0", "result_class": "pass"},
                    ],
                }]
            return item
        provider.next_item = next_item  # type: ignore[method-assign]
        provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {"path": "src/calc.py", "content": fixed_content}}]},
            {"done": True, "summary": "fixed", "files": ["src/calc.py"],
             "issue_results": [{"finding_id": "fnd-open-1", "resolution": "fixed", "summary": "fixed"}]},
            {"text": "{bad json"},
            {"verdict": "pass", "issues": [], "summary": "verified after format retry"},
        ]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] in {"done", "needs_human"}, result
        cp_id = task.get("review_checkpoint_id")
        attempts = load_reviewer_attempts(env.bench.run_directory(run), "T-01", cp_id)
        assert [a["attempt_no"] for a in attempts] == [1, 2]
        assert attempts[0]["status"] == "failed" and attempts[1]["status"] == "completed"
        assert attempts[0]["request_id"] and attempts[1]["request_id"] and attempts[0]["request_id"] != attempts[1]["request_id"]
        ledger = json.loads((env.bench.run_directory(run) / "budget_ledger.json").read_text())
        reviewer_reqs = [r for r in ledger["records"].values() if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
        assert len(reviewer_reqs) == 2
        assert {r["request_id"] for r in reviewer_reqs} == {attempts[0]["request_id"], attempts[1]["request_id"]}
    finally:
        await env.bench.close()


async def test_tampered_controlled_checkpoint_evidence_stops_without_model(tmp_path, monkeypatch):
    import json
    env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        cdir = env.bench.run_directory(run) / "evidence/review_checkpoints/T-01" / cp_id
        target = cdir / "review-input"
        data = json.loads(target.read_text())
        data["tampered"] = True
        target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        calls_before = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human"
        assert len(env.provider.calls) == calls_before
    finally:
        await env.bench.close()


async def test_gates_completed_already_merged_without_merge_record_not_accepted(tmp_path, monkeypatch):
    env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch)
    try:
        import json as _json
        from app.workflow.rework.review_checkpoint import (
            advance_checkpoint, load_review_checkpoint, store_controlled_json,
        )
        from app.workspace.gitops import merge
        run, task = env.run, env.run.tasks["T-01"]
        cdir = env.bench.run_directory(run) / "evidence/review_checkpoints/T-01" / cp_id
        cp = load_review_checkpoint(env.bench.run_directory(run), "T-01", cp_id)
        store_controlled_json(env.bench.run_directory(run), "T-01", cp_id, "gates", {"post_gate": {"ok": True}})
        # Manually merge candidate into integration before recovery, but do not record merge-result.
        branch = env.bench._task_branch(run, "T-01")
        merged = merge(env.repo, branch)
        assert merged["ok"] is True
        advance_checkpoint(env.bench.run_directory(run), cp, expected_phase="review_requested",
                           next_phase="reviewer_completed")
        cp = load_review_checkpoint(env.bench.run_directory(run), "T-01", cp_id)
        advance_checkpoint(env.bench.run_directory(run), cp, expected_phase="reviewer_completed",
                           next_phase="gates_completed")
        before_calls = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] != "done"
        assert task["state"] != "accepted"
        assert len(env.provider.calls) == before_calls  # never reruns Coder/Reviewer
    finally:
        await env.bench.close()


async def test_response_persisted_but_attempt_sink_failure_blocks_merge(tmp_path, monkeypatch):
    from app.workflow.rework import review_checkpoint as cp_module
    from app.workflow.rework.review_checkpoint import CheckpointError
    env = await _env(tmp_path, enabled=True)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        task["review_ledger"] = _ledger(head_sha(env.repo))
        fixed_content = "def add(a, b):\n    return a + b  # fixed\n"
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {"path": "src/calc.py", "content": fixed_content}}]},
            {"done": True, "summary": "fixed", "files": ["src/calc.py"],
             "issue_results": [{"finding_id": "fnd-open-1", "resolution": "fixed", "summary": "fixed"}]},
            {"verdict": "pass", "issues": [], "summary": "after response persistence fails"},
        ]
        real_store = cp_module.store_reviewer_attempt
        def fail_on_completed(*args, **kwargs):
            if kwargs.get("status") == "completed":
                raise CheckpointError("post_send_disk_write_failed")
            return real_store(*args, **kwargs)
        monkeypatch.setattr(cp_module, "store_reviewer_attempt", fail_on_completed)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human"
        assert len(env.provider.calls) == 3  # 2 coder + 1 reviewer, no resend
        assert task["state"] == "needs_human"
        assert task.get("last_error")
    finally:
        await env.bench.close()


async def _gates_checkpoint_env(tmp_path, monkeypatch):
    env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch)
    from app.workflow.rework.review_checkpoint import advance_checkpoint, load_review_checkpoint, store_controlled_json
    run = env.run
    run_dir = env.bench.run_directory(run)
    cp = load_review_checkpoint(run_dir, "T-01", cp_id)
    store_controlled_json(run_dir, "T-01", cp_id, "reviewer-response", {"verdict": "fail", "issues": [], "summary": "stub"})
    store_controlled_json(run_dir, "T-01", cp_id, "gates", {"post_gate": {"ok": True}})
    advance_checkpoint(run_dir, cp, expected_phase="review_requested", next_phase="gates_completed",
                       updates={"post_gate_ok": True})
    return env, cp_id


async def test_gates_completed_regression_ok_without_valid_merge_record_not_accepted(tmp_path, monkeypatch):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        from app.services import runtime as runtime_module
        from app.workflow.rework.review_checkpoint import store_controlled_json
        run, task = env.run, env.run.tasks["T-01"]
        run_dir = env.bench.run_directory(run)
        base = head_sha(env.repo)
        candidate = checked = runtime_module.checked_git(env.repo, "rev-parse", f"run/{run.id}/task/T-01")
        # reg_ev claims success but there is no merge-result/merge relation.
        store_controlled_json(run_dir, "T-01", cp_id, "regression-result", {
            "candidate_commit": candidate, "merge_head": base, "integration_head": base,
            "ok": True, "rolled_back": False,
        })
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human"
        assert task["state"] == "needs_human"
        assert "merge-result" in str(task.get("last_error") or "") or "merge" in str(task.get("last_error") or "").lower()
        assert head_sha(env.repo) == base
    finally:
        await env.bench.close()


async def test_gates_completed_failed_rollback_not_recorded_as_rolled_back(tmp_path, monkeypatch):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        import json
        from app.services import runtime as runtime_module
        from app.workflow.rework.review_checkpoint import store_controlled_json
        run, task = env.run, env.run.tasks["T-01"]
        run_dir = env.bench.run_directory(run)
        base = head_sha(env.repo)
        branch = f"run/{run.id}/task/T-01"
        merged = runtime_module.merge(env.repo, branch)
        assert merged["ok"]
        merge_head = checked_head = runtime_module.checked_git(env.repo, "rev-parse", "HEAD")
        candidate = runtime_module.checked_git(env.repo, "rev-parse", branch)
        store_controlled_json(run_dir, "T-01", cp_id, "merge-result", {
            "candidate_commit": candidate, "before_sha": base, "merge_head": merge_head,
            "integration_sha": base, "ok": True,
        })
        store_controlled_json(run_dir, "T-01", cp_id, "regression-result", {
            "candidate_commit": candidate, "merge_head": merge_head, "integration_head": merge_head,
            "ok": False, "rolled_back": False, "rollback_to": base,
        })
        monkeypatch.setattr(runtime_module, "rollback_merge", lambda repo, before: None)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human"
        assert runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == merge_head
        stored = json.loads((env.bench.run_directory(run) / "evidence/review_checkpoints/T-01" / cp_id / "regression-result").read_text())
        assert stored["rolled_back"] is False
        assert str(task.get("last_error") or "")
    finally:
        await env.bench.close()


async def test_recovery_stops_when_head_moves_during_successful_regression(tmp_path, monkeypatch):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        from app.services import runtime as runtime_module
        from app.workflow.rework.review_checkpoint import checkpoint_directory, store_controlled_json
        from app.workspace.gitops import commit

        run, task = env.run, env.run.tasks["T-01"]
        run_dir = env.bench.run_directory(run)
        base = head_sha(env.repo)
        branch = f"run/{run.id}/task/T-01"
        merged = runtime_module.merge(env.repo, branch)
        assert merged["ok"] is True
        merge_head = runtime_module.checked_git(env.repo, "rev-parse", "HEAD")
        candidate = runtime_module.checked_git(env.repo, "rev-parse", branch)
        store_controlled_json(run_dir, "T-01", cp_id, "merge-result", {
            "candidate_commit": candidate, "before_sha": base, "merge_head": merge_head,
            "integration_sha": base, "ok": True,
        })
        calls = {"regression": 0, "external_head": ""}
        async def external_move_regression(run_arg, repo, code=""):
            calls["regression"] += 1
            (repo / "external-during-regression.txt").write_text("external\n", encoding="utf-8")
            calls["external_head"] = commit(repo, "external move during regression")
            return {"ok": True}
        monkeypatch.setattr(env.bench, "_run_regression", external_move_regression)
        before_provider_calls = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert calls["regression"] == 1
        assert result["state"] == "needs_human"
        assert task["state"] == "needs_human"
        assert "HEAD" in str(task.get("last_error") or "") and ("变化" in str(task.get("last_error") or "") or "改变" in str(task.get("last_error") or ""))
        assert calls["external_head"] and runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == calls["external_head"]
        assert len(env.provider.calls) == before_provider_calls
        cdir = checkpoint_directory(run_dir, "T-01") / cp_id
        assert not (cdir / "regression-result").exists()
    finally:
        await env.bench.close()


@pytest.mark.parametrize("before_mode", ["missing", "empty", "wrong"])
async def test_gates_completed_bad_before_sha_stops_before_regression(tmp_path, monkeypatch, before_mode):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        from app.services import runtime as runtime_module
        from app.workflow.rework.review_checkpoint import checkpoint_directory, store_controlled_json
        run, task = env.run, env.run.tasks["T-01"]
        run_dir = env.bench.run_directory(run)
        base = head_sha(env.repo)
        branch = f"run/{run.id}/task/T-01"
        merged = runtime_module.merge(env.repo, branch)
        assert merged["ok"]
        merge_head = runtime_module.checked_git(env.repo, "rev-parse", "HEAD")
        candidate = runtime_module.checked_git(env.repo, "rev-parse", branch)
        merge_ev = {"candidate_commit": candidate, "merge_head": merge_head,
                    "integration_sha": base, "ok": True}
        if before_mode == "empty":
            merge_ev["before_sha"] = ""
        elif before_mode == "wrong":
            merge_ev["before_sha"] = "deadbeef" * 5
        store_controlled_json(run_dir, "T-01", cp_id, "merge-result", merge_ev)
        calls = {"regression": 0}
        async def reg(run_arg, repo, code=""):
            calls["regression"] += 1
            return {"ok": True}
        monkeypatch.setattr(env.bench, "_run_regression", reg)
        provider_before = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human"
        assert task["state"] == "needs_human"
        assert calls["regression"] == 0
        assert len(env.provider.calls) == provider_before
        assert runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == merge_head
        cdir = checkpoint_directory(run_dir, "T-01") / cp_id
        assert not (cdir / "regression-result").exists()
        err = str(task.get("last_error") or "")
        assert any(w in err for w in ("before_sha", "基线", "merge-result", "merge"))
    finally:
        await env.bench.close()


async def test_gates_completed_pre_merge_recovery_merges_regresses_and_is_idempotent(tmp_path, monkeypatch):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        from app.services import runtime as runtime_module
        from app.workflow.rework.review_checkpoint import checkpoint_directory
        run, task = env.run, env.run.tasks["T-01"]
        run_dir = env.bench.run_directory(run)
        base = head_sha(env.repo)
        calls = {"regression": 0, "merge": 0}
        async def reg(run_arg, repo, code=""):
            calls["regression"] += 1
            return {"ok": True}
        orig_merge = runtime_module.merge
        def count_merge(repo, branch):
            calls["merge"] += 1
            return orig_merge(repo, branch)
        monkeypatch.setattr(env.bench, "_run_regression", reg)
        monkeypatch.setattr(runtime_module, "merge", count_merge)
        provider_before = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        assert task["state"] in {"accepted", "done"}
        assert calls["regression"] == 1 and calls["merge"] == 1
        assert len(env.provider.calls) == provider_before
        branch = f"run/{run.id}/task/T-01"
        candidate = runtime_module.checked_git(env.repo, "rev-parse", branch)
        head = runtime_module.checked_git(env.repo, "rev-parse", "HEAD")
        assert head != base
        assert runtime_module.checked_git(env.repo, "merge-base", "--is-ancestor", candidate, "HEAD") == ""
        cdir = checkpoint_directory(run_dir, "T-01") / cp_id
        assert (cdir / "merge-result").is_file() and (cdir / "regression-result").is_file()
        again = await env.bench.execute_task(run, "T-01")
        assert again["state"] == "done"
        assert calls["regression"] == 1 and calls["merge"] == 1
        assert len(env.provider.calls) == provider_before
        assert runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == head
    finally:
        await env.bench.close()


async def test_gates_completed_already_merged_runs_regression_without_rerun_merge(tmp_path, monkeypatch):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        from app.services import runtime as runtime_module
        from app.workflow.rework.review_checkpoint import store_controlled_json
        run, task = env.run, env.run.tasks["T-01"]
        run_dir = env.bench.run_directory(run)
        base = head_sha(env.repo)
        branch = f"run/{run.id}/task/T-01"
        merged = runtime_module.merge(env.repo, branch)
        assert merged["ok"]
        merge_head = runtime_module.checked_git(env.repo, "rev-parse", "HEAD")
        candidate = runtime_module.checked_git(env.repo, "rev-parse", branch)
        store_controlled_json(run_dir, "T-01", cp_id, "merge-result", {
            "candidate_commit": candidate, "before_sha": base, "merge_head": merge_head,
            "integration_sha": base, "ok": True,
        })
        calls = {"regression": 0, "merge": 0}
        async def reg(run_arg, repo, code=""):
            calls["regression"] += 1
            return {"ok": True}
        orig_merge = runtime_module.merge
        def count_merge(repo, branch):
            calls["merge"] += 1
            return orig_merge(repo, branch)
        monkeypatch.setattr(env.bench, "_run_regression", reg)
        monkeypatch.setattr(runtime_module, "merge", count_merge)
        provider_before = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        assert calls["regression"] == 1 and calls["merge"] == 0
        assert len(env.provider.calls) == provider_before
        assert runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == merge_head
    finally:
        await env.bench.close()


async def test_gates_completed_regression_interrupted_then_resumes_without_merge_rerun(tmp_path, monkeypatch):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        from app.services import runtime as runtime_module
        from app.workflow.rework.review_checkpoint import checkpoint_directory, store_controlled_json
        run, task = env.run, env.run.tasks["T-01"]
        run_dir = env.bench.run_directory(run)
        base = head_sha(env.repo)
        branch = f"run/{run.id}/task/T-01"
        merged = runtime_module.merge(env.repo, branch)
        assert merged["ok"]
        merge_head = runtime_module.checked_git(env.repo, "rev-parse", "HEAD")
        candidate = runtime_module.checked_git(env.repo, "rev-parse", branch)
        store_controlled_json(run_dir, "T-01", cp_id, "merge-result", {
            "candidate_commit": candidate, "before_sha": base, "merge_head": merge_head,
            "integration_sha": base, "ok": True,
        })
        calls = {"regression": 0, "merge": 0}
        async def fail_reg(run_arg, repo, code=""):
            calls["regression"] += 1
            raise RuntimeError("regression interrupted")
        orig_merge = runtime_module.merge
        def count_merge(repo, branch):
            calls["merge"] += 1
            return orig_merge(repo, branch)
        monkeypatch.setattr(runtime_module, "merge", count_merge)
        provider_before = len(env.provider.calls)
        monkeypatch.setattr(env.bench, "_run_regression", fail_reg)
        first = await env.bench.execute_task(run, "T-01")
        assert first["state"] == "needs_human"
        cdir = checkpoint_directory(run_dir, "T-01") / cp_id
        assert not (cdir / "regression-result").exists()
        assert runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == merge_head
        async def ok_reg(run_arg, repo, code=""):
            calls["regression"] += 1
            return {"ok": True}
        monkeypatch.setattr(env.bench, "_run_regression", ok_reg)
        second = await env.bench.execute_task(run, "T-01")
        assert second["state"] == "done", second
        assert calls["regression"] == 2 and calls["merge"] == 0
        assert len(env.provider.calls) == provider_before
        assert runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == merge_head
        assert (cdir / "regression-result").is_file()
    finally:
        await env.bench.close()


async def test_gates_completed_stored_success_replays_without_regression_or_merge(tmp_path, monkeypatch):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        from app.services import runtime as runtime_module
        from app.workflow.rework.review_checkpoint import store_controlled_json
        run, task = env.run, env.run.tasks["T-01"]
        run_dir = env.bench.run_directory(run)
        base = head_sha(env.repo)
        branch = f"run/{run.id}/task/T-01"
        merged = runtime_module.merge(env.repo, branch)
        assert merged["ok"]
        merge_head = runtime_module.checked_git(env.repo, "rev-parse", "HEAD")
        candidate = runtime_module.checked_git(env.repo, "rev-parse", branch)
        store_controlled_json(run_dir, "T-01", cp_id, "merge-result", {
            "candidate_commit": candidate, "before_sha": base, "merge_head": merge_head,
            "integration_sha": base, "ok": True,
        })
        store_controlled_json(run_dir, "T-01", cp_id, "regression-result", {
            "candidate_commit": candidate, "merge_head": merge_head, "integration_head": merge_head,
            "ok": True, "rolled_back": False,
        })
        calls = {"regression": 0, "merge": 0}
        async def reg(*a, **k):
            calls["regression"] += 1
            return {"ok": True}
        orig_merge = runtime_module.merge
        def count_merge(*a, **k):
            calls["merge"] += 1
            return orig_merge(*a, **k)
        monkeypatch.setattr(env.bench, "_run_regression", reg)
        monkeypatch.setattr(runtime_module, "merge", count_merge)
        provider_before = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        assert task["state"] in {"accepted", "done"}
        assert calls["regression"] == 0 and calls["merge"] == 0
        assert len(env.provider.calls) == provider_before
        assert runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == merge_head
    finally:
        await env.bench.close()


async def test_gates_completed_failed_regression_actually_rolls_back_and_audits(tmp_path, monkeypatch):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        import json
        from app.services import runtime as runtime_module
        from app.workflow.rework.review_checkpoint import checkpoint_directory, store_controlled_json
        run, task = env.run, env.run.tasks["T-01"]
        run_dir = env.bench.run_directory(run)
        base = head_sha(env.repo)
        branch = f"run/{run.id}/task/T-01"
        merged = runtime_module.merge(env.repo, branch)
        assert merged["ok"]
        merge_head = runtime_module.checked_git(env.repo, "rev-parse", "HEAD")
        candidate = runtime_module.checked_git(env.repo, "rev-parse", branch)
        store_controlled_json(run_dir, "T-01", cp_id, "merge-result", {
            "candidate_commit": candidate, "before_sha": base, "merge_head": merge_head,
            "integration_sha": base, "ok": True,
        })
        calls = {"regression": 0, "rollback": 0}
        async def fail_reg(run_arg, repo, code=""):
            calls["regression"] += 1
            return {"ok": False, "reason": "regression failed in recovery"}
        orig_rollback = runtime_module.rollback_merge
        def count_rollback(repo, before):
            calls["rollback"] += 1
            return orig_rollback(repo, before)
        monkeypatch.setattr(env.bench, "_run_regression", fail_reg)
        monkeypatch.setattr(runtime_module, "rollback_merge", count_rollback)
        provider_before = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human"
        assert task["state"] != "accepted"
        assert calls["regression"] == 1 and calls["rollback"] == 1
        assert runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == base
        import subprocess
        assert subprocess.run(["git", "-C", str(env.repo), "merge-base", "--is-ancestor", candidate, "HEAD"]).returncode != 0
        assert len(env.provider.calls) == provider_before
        cdir = checkpoint_directory(run_dir, "T-01") / cp_id
        stored = json.loads((cdir / "regression-result").read_text())
        assert stored["ok"] is False and stored["rolled_back"] is True
        assert stored["rollback_verified_head"] == base
        err = str(task.get("last_error") or "")
        assert "回归" in err or "回滚" in err
    finally:
        await env.bench.close()


async def _normal_fullflow_env(tmp_path):
    """Prepare a normal full-flow env with dynamic valid Reviewer evidence."""
    import hashlib
    from app.workflow.rework.review_checks import authorized_acceptance_checks
    from app.workspace.projects import checked_git
    env = await _env(tmp_path, enabled=True)
    run, task = env.run, env.run.tasks["T-01"]
    base = head_sha(env.repo)
    task["review_ledger"] = _ledger(base)
    approved = authorized_acceptance_checks(env.card)["T-01:acceptance:0"]
    fixed = "def add(a, b):\n    return a + b  # fixed per review\n"
    provider = env.provider
    original_next = provider.next_item
    def next_item(slot, messages, **kwargs):
        item = original_next(slot, messages, **kwargs)
        if isinstance(item, dict) and item.get("verdict") == "pass":
            head = checked_git(env.repo, "rev-parse", f"run/{run.id}/task/T-01")
            item = dict(item)
            item["finding_decisions"] = [{
                "finding_id": "fnd-open-1", "action": "resolved", "summary": "fixed",
                "evidence_items": [
                    {"kind": "candidate_span", "relative_path": "src/calc.py", "start_line": 2,
                     "end_line": 2, "excerpt_sha256": hashlib.sha256(fixed.splitlines()[1].encode()).hexdigest(),
                     "candidate_commit": head},
                    {"kind": "command_result", "check_id": "T-01:acceptance:0",
                     "check_digest": approved["check_digest"], "candidate_commit": head,
                     "result_id": "T-01:acceptance:0", "result_class": "pass"},
                ],
            }]
        return item
    provider.next_item = next_item  # type: ignore[method-assign]
    provider.queue = [
        {"tool_calls": [{"name": "write_file", "arguments": {"path": "src/calc.py", "content": fixed}}]},
        {"done": True, "summary": "fixed", "files": ["src/calc.py"],
         "issue_results": [{"finding_id": "fnd-open-1", "resolution": "fixed", "summary": "fixed"}]},
        {"verdict": "pass", "issues": [], "summary": "verified"},
    ]
    return env, base, fixed


def _wrap_target_store(monkeypatch, target_name, fail_on_second=False):
    from app.workflow.rework import review_checkpoint as cp_module
    original = cp_module.store_controlled_json
    counts = {"hit": 0}
    def wrapper(run_dir, task_code, checkpoint_id, name, data):
        if name == target_name:
            counts["hit"] += 1
            if not fail_on_second or counts["hit"] >= 2:
                raise cp_module.CheckpointError(f"injected_write_failure:{name}")
        return original(run_dir, task_code, checkpoint_id, name, data)
    monkeypatch.setattr(cp_module, "store_controlled_json", wrapper)
    return counts


@pytest.mark.parametrize("target", ["gates", "merge-result", "regression-result"])
async def test_normal_merge_evidence_write_failure_never_accepts(tmp_path, monkeypatch, target):
    import app.services.runtime as runtime_module
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        counts = _wrap_target_store(monkeypatch, target)
        merge_calls = {"n": 0}
        reg_calls = {"n": 0}
        rollback_calls = {"n": 0}
        orig_merge = runtime_module.merge
        orig_rollback = runtime_module.rollback_merge
        async def orig_reg(run_arg, repo, code=""):
            reg_calls["n"] += 1
            return {"ok": True}
        def count_merge(repo, branch):
            merge_calls["n"] += 1
            return orig_merge(repo, branch)
        def count_rollback(repo, before):
            rollback_calls["n"] += 1
            return orig_rollback(repo, before)
        monkeypatch.setattr(env.bench, "_run_regression", orig_reg)
        monkeypatch.setattr(runtime_module, "merge", count_merge)
        monkeypatch.setattr(runtime_module, "rollback_merge", count_rollback)
        provider_before = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert counts["hit"] >= 1
        assert result["state"] == "needs_human", result
        assert task["state"] != "accepted"
        assert task["last_error"] and "落盘失败" in task["last_error"]
        if target == "gates":
            assert merge_calls["n"] == 0 and reg_calls["n"] == 0 and rollback_calls["n"] == 0
            assert head_sha(env.repo) == base
        elif target == "merge-result":
            assert merge_calls["n"] == 1 and reg_calls["n"] == 0 and rollback_calls["n"] == 1
            assert head_sha(env.repo) == base  # verified rollback
        else:
            assert merge_calls["n"] == 1 and reg_calls["n"] == 1 and rollback_calls["n"] == 0
            import json
            from app.workflow.rework.review_checkpoint import checkpoint_directory
            cp_id = task["review_checkpoint_id"]
            cdir = checkpoint_directory(env.bench.run_directory(run), "T-01") / cp_id
            merge_ev = json.loads((cdir / "merge-result").read_text())
            assert head_sha(env.repo) == merge_ev["merge_head"] and merge_ev["ok"] is True
            assert not (cdir / "regression-result").exists()
        # Normal flow made exactly 2 Coder + 1 Reviewer calls; failure/stop added none.
        assert len(env.provider.calls) == 3
        assert provider_before == 0
    finally:
        await env.bench.close()


async def test_normal_gates_completed_advance_failure_never_merges(tmp_path, monkeypatch):
    import app.services.runtime as runtime_module
    from app.workflow.rework import review_checkpoint as cp_module
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        original = cp_module.advance_checkpoint
        hits = {"n": 0}
        def fail_advance(run_dir, checkpoint, *, expected_phase, next_phase, updates=None):
            if next_phase == "gates_completed":
                hits["n"] += 1
                raise cp_module.CheckpointStateError("injected_gates_completed_advance_failure")
            return original(run_dir, checkpoint, expected_phase=expected_phase, next_phase=next_phase, updates=updates)
        monkeypatch.setattr(cp_module, "advance_checkpoint", fail_advance)
        merge_calls = {"n": 0}
        orig_merge = runtime_module.merge
        def count_merge(repo, branch):
            merge_calls["n"] += 1
            return orig_merge(repo, branch)
        monkeypatch.setattr(runtime_module, "merge", count_merge)
        result = await env.bench.execute_task(run, "T-01")
        assert hits["n"] == 1
        assert result["state"] == "needs_human", result
        assert task["state"] != "accepted"
        assert "检查点落盘失败" in str(task["last_error"])
        assert merge_calls["n"] == 0 and head_sha(env.repo) == base
    finally:
        await env.bench.close()


async def test_normal_regression_result_write_failure_on_failed_regression_rolls_back(tmp_path, monkeypatch):
    import app.services.runtime as runtime_module
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        counts = _wrap_target_store(monkeypatch, "regression-result")
        reg_calls = {"n": 0}
        rollback_calls = {"n": 0}
        async def fail_reg(run_arg, repo, code=""):
            reg_calls["n"] += 1
            return {"ok": False, "reason": "injected regression failure"}
        orig_rollback = runtime_module.rollback_merge
        def count_rollback(repo, before):
            rollback_calls["n"] += 1
            return orig_rollback(repo, before)
        monkeypatch.setattr(env.bench, "_run_regression", fail_reg)
        monkeypatch.setattr(runtime_module, "rollback_merge", count_rollback)
        result = await env.bench.execute_task(run, "T-01")
        assert counts["hit"] >= 1
        assert result["state"] == "needs_human", result
        assert task["state"] != "accepted"
        assert reg_calls["n"] == 1 and rollback_calls["n"] == 1
        assert head_sha(env.repo) == base
        assert "回归失败结果落盘失败" in str(task["last_error"])
    finally:
        await env.bench.close()


async def test_normal_regression_moves_head_externally_stops_and_preserves_commit(tmp_path, monkeypatch):
    import subprocess
    import app.services.runtime as runtime_module
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        external = {"sha": "", "reg": 0}
        async def moving_reg(run_arg, repo, code=""):
            external["reg"] += 1
            (repo / "external.txt").write_text("other worker change\n")
            subprocess.run(["git", "-C", str(repo), "add", "external.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "external during regression"], check=True)
            external["sha"] = runtime_module.checked_git(repo, "rev-parse", "HEAD")
            return {"ok": True}
        monkeypatch.setattr(env.bench, "_run_regression", moving_reg)
        provider_before = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert external["reg"] == 1
        assert result["state"] == "needs_human", result
        assert task["state"] != "accepted"
        assert "HEAD" in str(task["last_error"]) and ("外部变化" in str(task["last_error"]) or "HEAD 发生" in str(task["last_error"]))
        assert runtime_module.checked_git(env.repo, "rev-parse", "HEAD") == external["sha"]
        assert (env.repo / "external.txt").read_text() == "other worker change\n"
        assert len(env.provider.calls) == 3  # 2 Coder + 1 Reviewer; no call after stop
    finally:
        await env.bench.close()


async def _dual_diff_env(tmp_path):
    import hashlib
    from app.execution.repair_baseline import prepare_task_baseline
    from app.workflow.rework.review_checks import authorized_acceptance_checks
    from app.workspace.gitops import create_worktree
    from app.workspace.projects import checked_git
    env = await _env(tmp_path, enabled=True)
    run, task = env.run, env.run.tasks["T-01"]
    # Integration base commit with marker BASE_MARKER.
    (env.repo / "src/calc.py").write_text("def add(a, b):\n    return a + b  # BASE_MARKER\n")
    commit(env.repo, "base marker")
    base = head_sha(env.repo)
    branch = f"run/{run.id}/task/T-01"
    wt = env.bench.run_directory(run) / "wt" / "T-01"
    create_worktree(env.repo, wt, branch, start_point=base)
    prepare_task_baseline(
        run_dir=env.bench.run_directory(run), run_id=run.id, code="T-01", task=task,
        approved_baseline_hashes={}, write_set=list(env.card.write_set),
        wt=wt, integration_sha=base,
    )
    (wt / "src/calc.py").write_text("def add(a, b):\n    return a + b  # PREVIOUS_MARKER\n")
    commit(wt, "previous candidate")
    previous = head_sha(wt)
    task["review_ledger"] = _ledger(previous)
    approved = authorized_acceptance_checks(env.card)["T-01:acceptance:0"]
    fixed = "def add(a, b):\n    return a + b  # CURRENT_MARKER\n"
    provider = env.provider
    original_next = provider.next_item
    def next_item(slot, messages, **kwargs):
        item = original_next(slot, messages, **kwargs)
        if isinstance(item, dict) and item.get("verdict") == "pass":
            head = checked_git(env.repo, "rev-parse", branch)
            item = dict(item)
            item["finding_decisions"] = [{
                "finding_id": "fnd-open-1", "action": "resolved", "summary": "fixed",
                "evidence_items": [
                    {"kind": "candidate_span", "relative_path": "src/calc.py", "start_line": 2,
                     "end_line": 2,
                     "excerpt_sha256": hashlib.sha256(fixed.splitlines()[1].encode()).hexdigest(),
                     "candidate_commit": head},
                    {"kind": "command_result", "check_id": "T-01:acceptance:0",
                     "check_digest": approved["check_digest"], "candidate_commit": head,
                     "result_id": "T-01:acceptance:0", "result_class": "pass"},
                ],
            }]
        return item
    provider.next_item = next_item  # type: ignore[method-assign]
    provider.queue = [
        {"tool_calls": [{"name": "write_file", "arguments": {"path": "src/calc.py", "content": fixed}}]},
        {"done": True, "summary": "fixed", "files": ["src/calc.py"],
         "issue_results": [{"finding_id": "fnd-open-1", "resolution": "fixed", "summary": "fixed"}]},
        {"verdict": "pass", "issues": [], "summary": "verified"},
    ]
    return env, base, previous, fixed


def _reviewer_messages(provider):
    # Last reviewer call is identifiable by schema containing CodeReview or no tools + message materials.
    for call in reversed(provider.calls):
        if call.get("schema"):
            return call["messages"]
    return provider.calls[-1]["messages"]


def _material(content: str, name: str) -> str:
    import re
    match = re.search(rf'<资料 name="{re.escape(name)}">\n?(.*?)\n?</资料>', content, re.S)
    assert match, f"missing material {name}"
    return match.group(1)


async def test_reviewer_outbound_dual_diff_labels_and_distinct_content_normal(tmp_path):
    env, base, previous, fixed = await _dual_diff_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        messages = _reviewer_messages(env.provider)
        user = messages[-1]["content"]
        cumulative = _material(user, "diff")
        cumulative_dup = _material(user, "cumulative_diff")
        round_diff = _material(user, "review_diff")
        assert cumulative == cumulative_dup
        assert "BASE_MARKER" in cumulative and "CURRENT_MARKER" in cumulative
        assert "PREVIOUS_MARKER" not in cumulative
        assert "PREVIOUS_MARKER" in round_diff and "CURRENT_MARKER" in round_diff
        assert "BASE_MARKER" not in round_diff
        assert cumulative != round_diff
        note = _material(user, "review_diff_note").strip()
        assert "累计" in note and "diff" in note.lower()
        cum_base = _material(user, "cumulative_diff_base").strip()
        cum_head = _material(user, "cumulative_diff_head").strip()
        rnd_base = _material(user, "review_diff_base").strip()
        rnd_head = _material(user, "review_diff_head").strip()
        assert cum_base == base and rnd_base == previous
        assert cum_head == rnd_head and cum_head and cum_head not in {base, previous}
        assert _material(user, "review_diff_kind").strip() == "round_changes"
        from app.workspace.projects import checked_git
        assert cum_head == checked_git(env.repo, "rev-parse", f"run/{run.id}/task/T-01")
    finally:
        await env.bench.close()


async def test_reviewer_outbound_dual_diff_labels_and_distinct_content_recovery(tmp_path, monkeypatch):
    from app.services import runtime as runtime_module
    env, base, previous, fixed = await _dual_diff_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        provider = env.provider
        # Pop the queued reviewer response so we can inject crash then reuse it.
        reviewer_item = provider.queue.pop()
        original_call = runtime_module.call_agent
        class Crash(BaseException):
            pass
        async def crash(name, *args, **kwargs):
            if name == "code_reviewer":
                raise Crash("simulated crash before reviewer")
            return await original_call(name, *args, **kwargs)
        monkeypatch.setattr(runtime_module, "call_agent", crash)
        try:
            try:
                await env.bench.execute_task(run, "T-01")
            except Crash:
                pass
            else:
                raise AssertionError("expected crash")
        finally:
            monkeypatch.setattr(runtime_module, "call_agent", original_call)
        provider.queue.append(reviewer_item)
        calls_before = len(provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        assert len(provider.calls) == calls_before + 1
        user = _reviewer_messages(provider)[-1]["content"]
        cumulative = _material(user, "diff")
        cumulative_dup = _material(user, "cumulative_diff")
        round_diff = _material(user, "review_diff")
        assert cumulative == cumulative_dup
        assert "BASE_MARKER" in cumulative and "CURRENT_MARKER" in cumulative
        assert "PREVIOUS_MARKER" in round_diff and "CURRENT_MARKER" in round_diff
        assert "BASE_MARKER" not in round_diff and "PREVIOUS_MARKER" not in cumulative
        assert cumulative != round_diff
        assert "累计" in _material(user, "review_diff_note").strip()
        assert _material(user, "cumulative_diff_base").strip() == base
        assert _material(user, "review_diff_base").strip() == previous
        cum_head = _material(user, "cumulative_diff_head").strip()
        assert cum_head == _material(user, "review_diff_head").strip()
        assert cum_head and cum_head not in {base, previous}
        assert _material(user, "review_diff_kind").strip() == "round_changes"
    finally:
        await env.bench.close()

def _enable_review_budget(run, task, *, total_requests=20, reviewer_requests=2, reviewer_tokens=8_000_000):
    task["card"]["points"] = max(int(task["card"].get("points") or 1), 8)
    policy = run.artifacts["review_repair_policy"]
    policy["budget"] = {
        "schema": 1, "policy_version": "review-repair-v2", "bound_run_id": run.id,
        "enabled": True, "total_requests": total_requests,
        "reviewer_reserved_requests": reviewer_requests,
        "reviewer_reserved_tokens": reviewer_tokens,
        "coder_max_requests": total_requests - reviewer_requests,
        "reviewer_max_attempts": reviewer_requests,
        "reviewer_max_response_bytes": 524288,
    }


async def _wrap_reviewer_fault(provider, fault: str):
    import asyncio
    original = provider.complete
    counts = {"reviewer": 0}
    async def complete(slot, messages, *, schema=None, tools=None, **kwargs):
        role = str(kwargs.get("role") or "")
        if role == "code_reviewer":
            counts["reviewer"] += 1
            if fault == "cancel":
                provider.calls.append({"slot": slot, "messages": messages, "schema": schema, "tools": tools})
                raise asyncio.CancelledError("injected_cancel_after_send")
            if fault == "timeout":
                provider.calls.append({"slot": slot, "messages": messages, "schema": schema, "tools": tools})
                raise TimeoutError("injected_timeout_after_send")
            if fault == "format_second_interrupt" and counts["reviewer"] == 2:
                provider.calls.append({"slot": slot, "messages": messages, "schema": schema, "tools": tools})
                raise TimeoutError("injected_timeout_during_format_retry")
            result = await original(slot, messages, schema=schema, tools=tools, **kwargs)
            if fault == "usage_unknown":
                result.usage_known = False
            return result
        return await original(slot, messages, schema=schema, tools=tools, **kwargs)
    provider.complete = complete  # type: ignore[method-assign]
    return counts


def _budget_ledger(env, run):
    import json
    return json.loads((env.bench.run_directory(run) / "budget_ledger.json").read_text())


async def test_reviewer_usage_unknown_stops_before_merge_and_recovery_no_replay(tmp_path):
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        _enable_review_budget(run, task)
        counts = await _wrap_reviewer_fault(env.provider, "usage_unknown")
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human", result
        assert task["state"] != "accepted"
        assert counts["reviewer"] == 1 and len(env.provider.calls) == 3
        assert head_sha(env.repo) == base
        assert "usage 未知" in str(task.get("last_error") or "")
        cp_id = task["review_checkpoint_id"]
        from app.workflow.rework.review_checkpoint import load_review_checkpoint
        cp = load_review_checkpoint(env.bench.run_directory(run), "T-01", cp_id)
        assert cp["phase"] == "needs_human"
        ledger = _budget_ledger(env, run)
        reviewer_reqs = [r for r in ledger["records"].values() if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
        assert len(reviewer_reqs) == 1
        assert reviewer_reqs[0]["status"] == "uncertain"
        assert reviewer_reqs[0]["usage_known"] is False and reviewer_reqs[0]["actual_tokens"] == 0
        hold = next(r for r in ledger["records"].values() if r.get("record_kind") == "hold")
        assert hold["status"] in {"held", "consumed"} and hold["remaining_requests"] == 1
        # Re-enter same checkpoint: no Coder rerun, no Reviewer resend, never accepted.
        before = len(env.provider.calls)
        again = await env.bench.execute_task(run, "T-01")
        assert again["state"] == "needs_human"
        assert len(env.provider.calls) == before
        assert task["state"] != "accepted" and head_sha(env.repo) == base
    finally:
        await env.bench.close()


async def test_recovery_usage_unknown_does_not_replay_success_response(tmp_path, monkeypatch):
    env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch, budget=True)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        counts = await _wrap_reviewer_fault(env.provider, "usage_unknown")
        env.provider.queue = [{"verdict": "pass", "issues": [], "summary": "should not merge"}]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human", result
        assert counts["reviewer"] == 1 and len(env.provider.calls) == 3, (counts, len(env.provider.calls), task.get("last_error"), task.get("review_checkpoint_phase"))
        assert task["state"] != "accepted"
        from app.workflow.rework.review_checkpoint import load_review_checkpoint
        assert load_review_checkpoint(env.bench.run_directory(run), "T-01", cp_id)["phase"] == "needs_human"
        ledger = _budget_ledger(env, run)
        reviewer_reqs = [r for r in ledger["records"].values() if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
        assert reviewer_reqs and reviewer_reqs[0]["status"] == "uncertain"
        before = len(env.provider.calls)
        again = await env.bench.execute_task(run, "T-01")
        assert again["state"] == "needs_human" and len(env.provider.calls) == before
    finally:
        await env.bench.close()


async def test_reviewer_cancel_after_send_preserves_reservation_and_no_resend(tmp_path):
    import asyncio
    import pytest
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        _enable_review_budget(run, task)
        counts = await _wrap_reviewer_fault(env.provider, "cancel")
        with pytest.raises(asyncio.CancelledError):
            await env.bench.execute_task(run, "T-01")
        assert counts["reviewer"] == 1 and len(env.provider.calls) == 3
        assert task["state"] != "accepted" and head_sha(env.repo) == base
        ledger = _budget_ledger(env, run)
        reviewer_reqs = [r for r in ledger["records"].values() if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
        assert len(reviewer_reqs) == 1 and reviewer_reqs[0]["status"] in {"reserved", "uncertain"}
        hold = next(r for r in ledger["records"].values() if r.get("record_kind") == "hold")
        assert hold["status"] in {"held", "consumed"} and hold["remaining_requests"] == 1
        before = len(env.provider.calls)
        again = await env.bench.execute_task(run, "T-01")
        assert again["state"] == "needs_human"
        assert len(env.provider.calls) == before and task["state"] != "accepted"
    finally:
        await env.bench.close()


async def test_reviewer_timeout_after_send_stops_without_automatic_resend(tmp_path):
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        _enable_review_budget(run, task)
        counts = await _wrap_reviewer_fault(env.provider, "timeout")
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human", result
        assert counts["reviewer"] == 1 and len(env.provider.calls) == 3
        assert task["state"] != "accepted" and head_sha(env.repo) == base
        ledger = _budget_ledger(env, run)
        reviewer_reqs = [r for r in ledger["records"].values() if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
        assert len(reviewer_reqs) == 1 and reviewer_reqs[0]["status"] == "uncertain"
        hold = next(r for r in ledger["records"].values() if r.get("record_kind") == "hold")
        assert hold["status"] in {"held", "consumed"} and hold["remaining_requests"] == 1
        before = len(env.provider.calls)
        again = await env.bench.execute_task(run, "T-01")
        assert again["state"] == "needs_human"
        assert len(env.provider.calls) == before and task["state"] != "accepted"
        assert head_sha(env.repo) == base
    finally:
        await env.bench.close()


async def test_reviewer_format_retry_second_request_interrupted(tmp_path):
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        _enable_review_budget(run, task)
        counts = await _wrap_reviewer_fault(env.provider, "format_second_interrupt")
        # First review attempt malformed; second (format correction) interrupted.
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {"path": "src/calc.py", "content": fixed}}]},
            {"done": True, "summary": "fixed", "files": ["src/calc.py"],
             "issue_results": [{"finding_id": "fnd-open-1", "resolution": "fixed", "summary": "fixed"}]},
            {"text": "{bad json"},
            {"verdict": "pass", "issues": [], "summary": "unused"},
        ]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human", result
        assert counts["reviewer"] == 2 and len(env.provider.calls) == 4
        assert task["state"] != "accepted" and head_sha(env.repo) == base
        ledger = _budget_ledger(env, run)
        reviewer_reqs = [r for r in ledger["records"].values() if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
        assert len(reviewer_reqs) == 2
        by_id = {r["request_id"]: r for r in reviewer_reqs}
        assert len(by_id) == 2
        from app.workflow.rework.review_checkpoint import load_reviewer_attempts
        attempts = load_reviewer_attempts(env.bench.run_directory(run), "T-01", task["review_checkpoint_id"])
        assert [a["attempt_no"] for a in attempts] == [1, 2]
        assert attempts[0]["status"] == "failed" and attempts[1]["status"] == "uncertain"
        attempt_ids = [str(a.get("request_id") or "") for a in attempts]
        assert all(attempt_ids) and len(set(attempt_ids)) == 2
        assert set(attempt_ids) == set(by_id)
        assert by_id[attempt_ids[0]]["status"] == "settled"
        assert by_id[attempt_ids[1]]["status"] == "uncertain"
        hold = next(r for r in ledger["records"].values() if r.get("record_kind") == "hold")
        assert hold["remaining_requests"] == 0
        before = len(env.provider.calls)
        again = await env.bench.execute_task(run, "T-01")
        assert again["state"] == "needs_human"
        assert len(env.provider.calls) == before and task["state"] != "accepted"
        assert head_sha(env.repo) == base
    finally:
        await env.bench.close()


async def test_gateway_controlled_strict_only_when_explicitly_enabled():
    from app.llm.gateway import Gateway
    from app.llm.providers import ScriptedProvider
    from app.settings import load_models
    models = load_models()
    # Old/default path: no strict flag, code_reviewer role keeps original timeout retry.
    provider = ScriptedProvider([TimeoutError("timeout1"), {"text": "ok", "tokens_in": 1, "tokens_out": 1}])
    gateway = Gateway(models, provider)
    result = await gateway.complete("design_author", [{"role": "user", "content": "x"}], role="code_reviewer")
    assert result.text == "ok" and len(provider.calls) == 2
    # Explicit controlled reviewer path: strict_provider_once stops after first provider exception.
    provider2 = ScriptedProvider([TimeoutError("timeout1"), {"text": "unused", "tokens_in": 1, "tokens_out": 1}])
    gateway2 = Gateway(models, provider2)
    try:
        await gateway2.complete("design_author", [{"role": "user", "content": "x"}],
                                role="code_reviewer", strict_provider_once=True)
    except Exception as exc:
        assert "timeout" in str(exc).lower() or type(exc).__name__ == "AgentOutputError"
    else:
        raise AssertionError("strict controlled reviewer must stop after first exception")
    assert len(provider2.calls) == 1


async def test_reviewer_malformed_with_unknown_usage_stops_before_format_retry(tmp_path):
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        _enable_review_budget(run, task)
        counts = await _wrap_reviewer_fault(env.provider, "usage_unknown")
        env.provider.queue = env.provider.queue[:2] + [
            {"text": "{bad json with unknown usage"},
            {"verdict": "pass", "issues": [], "summary": "must not be requested"},
        ]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human", result
        assert counts["reviewer"] == 1 and len(env.provider.calls) == 3
        assert task["state"] != "accepted" and head_sha(env.repo) == base
        ledger = _budget_ledger(env, run)
        reviewer_reqs = [r for r in ledger["records"].values() if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
        assert len(reviewer_reqs) == 1 and reviewer_reqs[0]["status"] == "uncertain"
        from app.workflow.rework.review_checkpoint import load_reviewer_attempts
        attempts = load_reviewer_attempts(env.bench.run_directory(run), "T-01", task["review_checkpoint_id"])
        assert [a["attempt_no"] for a in attempts] == [1]
        assert attempts[0]["status"] == "uncertain" and attempts[0]["request_id"] == reviewer_reqs[0]["request_id"]
        before = len(env.provider.calls)
        again = await env.bench.execute_task(run, "T-01")
        assert again["state"] == "needs_human" and len(env.provider.calls) == before
    finally:
        await env.bench.close()


async def test_unrelated_unknown_usage_on_shared_gateway_does_not_stop_current_response(tmp_path):
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        _enable_review_budget(run, task)
        provider = env.provider
        original = provider.complete
        async def complete(slot, messages, *, schema=None, tools=None, **kwargs):
            role = str(kwargs.get("role") or "")
            result = await original(slot, messages, schema=schema, tools=tools, **kwargs)
            if role == "code_reviewer":
                # Simulate an unrelated concurrent request on the same Gateway
                # having unknown usage; this current response has known usage.
                result.usage_known = True
                env.bench.gateway.stats["unknown_usage_calls"] = int(
                    env.bench.gateway.stats.get("unknown_usage_calls", 0)
                ) + 1
            return result
        provider.complete = complete  # type: ignore[method-assign]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        assert task["review_ledger"]["findings"][0]["status"] == "resolved"
    finally:
        await env.bench.close()

@pytest.mark.parametrize("checkpoint_kind", ["prepared", "mergeable"])
@pytest.mark.parametrize("condition", ["dep_reconciliation", "terminated", "human_locked"])
async def test_recovery_blocked_by_precedence_conditions(tmp_path, monkeypatch, checkpoint_kind, condition):
    from app.errors import GrantRejected
    import app.services.runtime as runtime_module
    from app.workflow.rework.review_checkpoint import load_review_checkpoint

    if checkpoint_kind == "prepared":
        env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch)
    else:
        env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        cp_before = load_review_checkpoint(env.bench.run_directory(run), "T-01", cp_id)
        provider_before = len(env.provider.calls)
        merge_calls = {"n": 0}
        reg_calls = {"n": 0}
        async def fail_reg(*args, **kwargs):
            reg_calls["n"] += 1
            raise AssertionError("regression must not run when precondition blocks recovery")
        monkeypatch.setattr(env.bench, "_run_regression", fail_reg)
        def fail_merge(*args, **kwargs):
            merge_calls["n"] += 1
            raise AssertionError("merge must not run when precondition blocks recovery")
        monkeypatch.setattr(runtime_module, "merge", fail_merge)
        task["needs_reconciliation"] = True
        if condition == "dep_reconciliation":
            run.tasks["T-99"] = {"code": "T-99", "state": "needs_human", "needs_reconciliation": True,
                                 "paused": True, "review_issues": [], "attempt_history": []}
            task["card"]["depends_on"] = ["T-99"]
            with pytest.raises(GrantRejected) as excinfo:
                await env.bench.execute_task(run, "T-01")
            assert "predecessors need manual reconciliation" in str(excinfo.value)
        elif condition == "terminated":
            run.status = "terminated"
            result = await env.bench.execute_task(run, "T-01")
            assert result["kind"] == "已终止", result
        else:
            task["locked_by"] = "human-owner"
            task["takeover_submit"] = False
            result = await env.bench.execute_task(run, "T-01")
            assert result["kind"] == "locked", result
            assert task["locked_by"] == "human-owner"
        assert len(env.provider.calls) == provider_before
        assert merge_calls["n"] == 0 and reg_calls["n"] == 0
        cp_after = load_review_checkpoint(env.bench.run_directory(run), "T-01", cp_id)
        assert cp_after["phase"] == cp_before["phase"]
        assert task["state"] not in {"accepted", "done"}
        assert task["needs_reconciliation"] is True
    finally:
        await env.bench.close()


async def test_checkpoint_recovery_clears_only_current_task_flags_and_persists(tmp_path, monkeypatch):
    env, cp_id = await _gates_checkpoint_env(tmp_path, monkeypatch)
    try:
        import json
        from app.workflow.rework.review_checkpoint import load_review_checkpoint
        run, task = env.run, env.run.tasks["T-01"]
        run.tasks["T-02"] = {
            "code": "T-02", "state": "needs_human", "needs_reconciliation": True,
            "paused": True, "review_issues": [], "attempt_history": [],
        }
        task["needs_reconciliation"] = True
        task["paused"] = True
        run.artifacts["workflow_needs_reconciliation"] = True
        run.artifacts["workflow_needs_reconciliation_tasks"] = ["T-01", "T-02"]
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "done", result
        assert task["state"] in {"done", "accepted"}
        assert task.get("needs_reconciliation") is False and task.get("paused") is False
        # Other task's flags are preserved untouched.
        assert run.tasks["T-02"]["needs_reconciliation"] is True and run.tasks["T-02"]["paused"] is True
        assert run.artifacts.get("workflow_needs_reconciliation") is True
        assert run.artifacts.get("workflow_needs_reconciliation_tasks") == ["T-02"]
        # Disk snapshot agrees with in-memory flags.
        snap = json.loads((env.bench.run_directory(run) / "snapshot.json").read_text())
        assert snap["tasks"]["T-01"].get("needs_reconciliation") is False
        assert snap["tasks"]["T-01"].get("paused") is False
        assert snap["tasks"]["T-02"]["needs_reconciliation"] is True
        assert snap["artifacts"]["workflow_needs_reconciliation_tasks"] == ["T-02"]
        assert load_review_checkpoint(env.bench.run_directory(run), "T-01", cp_id)["phase"] == "gates_completed"
    finally:
        await env.bench.close()




async def test_no_business_merge_mode_blocks_normal_and_recovery_without_merge(tmp_path, monkeypatch):
    import app.services.runtime as runtime_module
    env, base, fixed = await _normal_fullflow_env(tmp_path)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        run.artifacts["review_repair_policy"]["no_business_merge"] = True
        merge_calls = {"n": 0}
        orig_merge = runtime_module.merge
        def count_merge(repo, branch):
            merge_calls["n"] += 1
            return orig_merge(repo, branch)
        monkeypatch.setattr(runtime_module, "merge", count_merge)
        provider_before = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human", result
        assert merge_calls["n"] == 0 and len(env.provider.calls) == provider_before + 3
        assert head_sha(env.repo) == base
        assert task["state"] != "done" and task["state"] != "accepted"
        assert "no_business_merge" in str(task.get("last_error") or "")
        # Recovery/retry entry must not merge or accept.
        again = await env.bench.execute_task(run, "T-01")
        assert again["state"] == "needs_human"
        assert merge_calls["n"] == 0 and len(env.provider.calls) == provider_before + 3
        assert head_sha(env.repo) == base
    finally:
        await env.bench.close()


async def test_recovery_no_business_merge_blocks_after_reviewer_completed_advance(tmp_path, monkeypatch):
    import app.services.runtime as runtime_module
    env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch, no_business_merge=True)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        env.provider.queue = [{"verdict": "pass", "issues": [], "summary": "verified"}]
        merge_calls = {"n": 0}
        reg_calls = {"n": 0}
        rollback_calls = {"n": 0}
        orig_merge = runtime_module.merge
        orig_rollback = runtime_module.rollback_merge
        def count_merge(repo, branch):
            merge_calls["n"] += 1
            return orig_merge(repo, branch)
        def count_rollback(repo, before):
            rollback_calls["n"] += 1
            return orig_rollback(repo, before)
        async def count_reg(run_arg, repo, code=""):
            reg_calls["n"] += 1
            return {"ok": True}
        monkeypatch.setattr(runtime_module, "merge", count_merge)
        monkeypatch.setattr(runtime_module, "rollback_merge", count_rollback)
        monkeypatch.setattr(env.bench, "_run_regression", count_reg)
        head_before = head_sha(env.repo)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human", result
        assert merge_calls["n"] == 0 and reg_calls["n"] == 0 and rollback_calls["n"] == 0
        assert head_sha(env.repo) == head_before
        assert task["state"] not in {"done", "accepted"}
        assert "no_business_merge" in str(task.get("last_error") or "")
        # Successful review verdict/ledger evidence is preserved for human
        # review, but no merge/accept side effect occurred.
        assert task["review_ledger"]["findings"][0]["status"] == "resolved"
    finally:
        await env.bench.close()


@pytest.mark.parametrize("mutation", ["delete_flag", "false_flag", "missing_policy"])
async def test_recovery_no_business_merge_flag_tamper_or_missing_cannot_degrade(tmp_path, monkeypatch, mutation):
    import app.services.runtime as runtime_module
    env, cp_id, _ = await _checkpoint_crash_env(tmp_path, monkeypatch, no_business_merge=True)
    try:
        run, task = env.run, env.run.tasks["T-01"]
        policy = run.artifacts["review_repair_policy"]
        if mutation == "delete_flag":
            policy.pop("no_business_merge", None)
        elif mutation == "false_flag":
            policy["no_business_merge"] = False
        else:
            run.artifacts.pop("review_repair_policy", None)
        merge_calls = {"n": 0}
        orig_merge = runtime_module.merge
        def count_merge(repo, branch):
            merge_calls["n"] += 1
            return orig_merge(repo, branch)
        monkeypatch.setattr(runtime_module, "merge", count_merge)
        env.provider.queue = [{"verdict": "pass", "issues": [], "summary": "must not merge"}]
        head_before = head_sha(env.repo)
        before_calls = len(env.provider.calls)
        result = await env.bench.execute_task(run, "T-01")
        assert result["state"] == "needs_human", result
        assert merge_calls["n"] == 0 and head_sha(env.repo) == head_before
        assert len(env.provider.calls) == before_calls
        assert task["state"] not in {"done", "accepted"}
    finally:
        await env.bench.close()
