"""Phase 6A A3: green commands cannot hide contract blockers; verified failures
short-circuit only through approved checks and survive restart."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.orchestrator.classify import failure_signature
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from app.services import runtime as runtime_module
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.rework.failures import record_failure
from app.workflow.rework.failure_context import probe_is_broken
from app.workflow.rework.retry import auto_rework_decision
from app.workspace.gitops import commit, head_sha
from app.workflow.rework.service import ReworkService


class _Provider(ScriptedProvider):
    def __init__(self) -> None:
        super().__init__()
        self.review_calls = 0

    def next_item(self, slot, messages, **kwargs):
        item = super().next_item(slot, messages, **kwargs)
        if isinstance(item, dict) and "verdict" in item:
            self.review_calls += 1
        return item

    def user_contents(self) -> list[str]:
        return [
            str(message.get("content") or "")
            for call in self.calls for message in call["messages"]
            if message.get("role") == "user"
        ]


def _card(acceptance_cmd: list[str], *, code: str = "T-01") -> TaskCard:
    return TaskCard(
        code=code, title="Bookkeeping records", kind="impl", module="M1", sources=["F1"],
        description="Record category and amount per contract", write_set=["src", "tests"],
        outputs=["src/calc.js"], depends_on=[], points=1, priority="P0", role="coder",
        acceptance=[AcceptanceCheck(
            cmd=acceptance_cmd, pass_criteria="real behavior assertions pass", from_criterion="F1",
        )],
    )


async def _env(tmp_path: Path, *, acceptance_cmd: list[str], seed: dict[str, str]):
    provider = _Provider()
    bench = Workbench(
        Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
        project_auto_push=False,
    )
    project = bench.create_project("phase6a-review")
    run = bench.create_run(project["id"], "contract review blockers")
    card = _card(acceptance_cmd)
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    bench._materialize_tasks(run)
    repo = bench._ensure_run_repo(run)
    for rel, content in seed.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    commit(repo, "seed review fixture")
    return SimpleNamespace(bench=bench, run=run, provider=provider, repo=repo, card=card)


def _review_requests(provider: _Provider) -> list[str]:
    return [call for call in provider.user_contents() if "code_reviewer" in str(call) or "任务卡" in str(call)]


async def test_green_command_cannot_hide_blocking_contract_review(tmp_path):
    marker = tmp_path / "model-text-must-not-run"
    seed = {
        "src/calc.js": "exports.record = () => ({ category: 'income', amount: '1.00' });\n",
        "tests/green.test.cjs": (
            "const fs=require('node:fs'); const assert=require('node:assert/strict');"
            "require('node:test')('state file exists',()=>assert.ok(fs.existsSync('src/calc.js')));\n"
        ),
    }
    env = await _env(tmp_path / "data", acceptance_cmd=["node", "--test", "tests/green.test.cjs"], seed=seed)
    env.run.limits["orchestrator"]["max_repair_rounds"] = 2
    env.provider.queue = [
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "src/calc.js",
            "content": "exports.record = () => ({ category: '收入', amount: 123.45 });\n",
        }}]},
        {"done": True, "summary": "implemented state", "files": ["src/calc.js"]},
        {"verdict": "pass", "issues": [
            {
                "text": "amount 必须是正数十进制字符串且最多两位小数",
                "blocking": True, "kind": "缺陷",
                "rule_id": "F1.amount", "contract_ref": "F1",
                "expected": "positive decimal string max 2 decimals",
                "actual": "numeric 123.45",
                "relative_path": "src/calc.js", "location": "src/calc.js:1",
                "repro_command": f"touch {marker}",
            },
            {
                "text": "category 合同值只能是 income|expense，不能直接暴露中文界面值",
                "blocking": True, "kind": "缺陷",
                "rule_id": "F1.category", "contract_ref": "F1",
                "expected": "income|expense",
                "actual": "收入",
                "relative_path": "src/calc.js",
            },
        ]},
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "src/calc.js",
            "content": "exports.record = () => ({ category: 'income', amount: '12.34' });\n",
        }}]},
        {"done": True, "summary": "fixed contract representation", "files": ["src/calc.js"]},
        {"verdict": "pass", "issues": []},
    ]
    try:
        result = await env.bench.execute_task(env.run, "T-01")
        assert result["state"] == "done"
        assert env.provider.review_calls == 2
        task = env.run.tasks["T-01"]
        # The green first command was real Node evidence, but the review
        # blocker stopped merge and produced concrete failure facts.
        first_record = json.loads(Path(task["failure_history"][0]["evidence_path"]).read_text(encoding="utf-8"))
        assert first_record["stage"] == "review"
        assert first_record["exit_code"] == 0 and first_record["exit_code_ran"] is True
        assert first_record["review_status"] == "fail"
        assert "positive decimal string" in first_record["summary"]
        assert "income|expense" in first_record["summary"]
        assert any("模型提供复现文本（平台未执行）" in item["text"] or "未执行" in str(item) for item in first_record["issues"]) or first_record["issues"][0].get("repro_status") == "unverified_model_text_not_executed"
        assert not marker.exists(), "reviewer free-text command must never execute"
        assert "positive decimal string" in task["failure_context"]["summary"]
        # The next coder turn sees the concrete blockers and expected values.
        next_coder = [text for text in env.provider.user_contents()
                      if "实现状态" in text or "src/calc.js" in text or "阻塞问题" in text]
        assert any("positive decimal string" in text and "income|expense" in text for text in next_coder)
        assert "12.34" in (env.repo / "src/calc.js").read_text(encoding="utf-8")
    finally:
        await env.bench.close()


@pytest.mark.parametrize(
    "review_item, command_output, command_exit, marker",
    [
        ({"verdict": "pass", "issues": [
            {"text": "blocking conflicts with pass", "blocking": True, "kind": "缺陷"},
        ]}, "1 passed", 0, "blocking conflicts"),
        ({"verdict": "fail", "issues": []}, "1 passed", 0, "未给出任何具体问题"),
        ({"foo": "not a review"}, "1 passed", 0, "格式"),
        ({"verdict": "pass", "issues": []}, "collected 0 items", 0, "zero_tests"),
        ({"verdict": "pass", "issues": []}, "1 skipped", 0, "all_skipped"),
        ({"verdict": "pass", "issues": []}, "all good", 0, "无法可靠证明"),
    ],
)
async def test_review_or_evidence_cannot_masquerade_pass(
    tmp_path, monkeypatch, review_item, command_output, command_exit, marker,
):
    seed = {"src/calc.js": "exports.record = 1;\n"}
    env = await _env(
        tmp_path / "data",
        acceptance_cmd=["python", "-m", "pytest", "-q"],
        seed=seed,
    )
    env.run.limits["orchestrator"]["max_repair_rounds"] = 1
    integration_before = head_sha(env.repo)
    monkeypatch.setattr(runtime_module, "run_command", AsyncMock(return_value={
        "exit_code": command_exit, "output": command_output, "timeout": False,
    }))
    env.provider.queue = [
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "src/calc.js", "content": "exports.record = 2;\n",
        }}]},
        {"done": True, "summary": "changed", "files": ["src/calc.js"]},
        review_item,
    ]
    if "foo" in review_item:
        env.provider.queue.append({"foo": "still malformed"})
    try:
        result = await env.bench.execute_task(env.run, "T-01")
        assert result["state"] != "done"
        assert head_sha(env.repo) == integration_before, "must never merge"
        task = env.run.tasks["T-01"]
        context = task["failure_context"]
        assert marker in context["summary"], context["summary"]
        assert context["review_status"] in {"fail", "commands_failed", "malformed"}
        if "foo" not in review_item:
            assert env.provider.review_calls == 1
    finally:
        await env.bench.close()


async def test_same_problem_different_failures_keep_distinct_evidence(tmp_path):
    env = await _env(
        tmp_path / "data",
        acceptance_cmd=["node", "--test", "tests/green.test.cjs"],
        seed={"src/calc.js": "exports.record = 1;\n"},
    )
    try:
        env.run.limits["orchestrator"]["max_repair_rounds"] = 1
        task = env.run.tasks["T-01"]
        env.bench._set_state(env.run, task, "scheduled")
        env.bench._begin_attempt(env.run, task, "T-01", repo=env.repo, branch=env.bench._task_branch(env.run, "T-01"))
        failures = [
            ("insufficient evidence: zero tests", [{"text": "insufficient evidence", "blocking": True}],
             {"exit_code": 0, "zero_tests": True, "insufficient_evidence": True, "review_status": "fail"}),
            ("test weakening: removed assertion", [{"text": "test-weakened tests/a.py", "blocking": True}],
             {"exit_code": 0, "review_status": "fail"}),
            ("contract blocking: category must be income|expense", [
                {"text": "category must be income|expense", "expected": "income|expense",
                 "actual": "收入", "blocking": True, "kind": "缺陷", "contract_ref": "F1"},
            ], {"exit_code": 0, "review_status": "fail"}),
        ]
        for output, issues, fields in failures:
            task["repair_rounds"] = 0
            task["state"] = "verifying"
            await env.bench._finish_failure(
                env.run, task, env.card, "代码缺陷", output, fields,
                stage="review", issues=issues,
            )
        history = task["failure_history"]
        assert len(history) == 3
        paths = [item["evidence_path"] for item in history]
        assert len(set(paths)) == 3
        for path in paths:
            assert Path(path).is_file()
        old = json.loads(Path(paths[0]).read_text(encoding="utf-8"))
        assert "insufficient evidence" in old["summary"]
        latest = task["failure_context"]
        assert "category must be income|expense" in latest["summary"]
        assert latest["issues"][0]["expected"] == "income|expense"
        visible = env.bench._task_visible_inputs(env.run, "T-01", env.card, task)
        assert any("category must be income|expense" in str(item.get("text")) for item in visible["review_issues"])
        assert "零" not in " ".join(str(item.get("text")) for item in visible["review_issues"])
        # Same diagnosed failure differing only in time/temp path/duration keeps
        # one stable signature; changed substance stays distinct.
        first = failure_signature("FAIL tests/a.py:12 2026-12-22T01:02:03 duration_ms: 12.5 ms assertion X")
        second = failure_signature("FAIL tests/a.py:99 2026-12-22T04:05:06 duration_ms: 99.1 ms assertion X")
        assert first == second
        assert failure_signature("FAIL tests/a.py:12 assertion Y") != first
        task["state"] = "failed"
        rows_before = (await ReworkService(env.bench).list_for_run(env.run.id))["items"]
        task["failure_context"] = {}
        first_report = await record_failure(env.bench, env.run, task, "代码缺陷", "assertion X at 2026-12-22T01:02:03 in /tmp/a")
        task["failure_context"] = {}
        second_report = await record_failure(env.bench, env.run, task, "代码缺陷", "assertion X at 2026-12-23T05:06:07 in /tmp/b")
        assert second_report.get("duplicate") is True
        assert second_report["problem_id"] == first_report["problem_id"]
        rows = (await ReworkService(env.bench).list_for_run(env.run.id))["items"]
        assert len(rows) == len(rows_before) + 1
        assert len([row for row in rows if row["problem_id"] == first_report["problem_id"]]) == 1
    finally:
        await env.bench.close()


async def test_verified_failure_short_circuits_reviewer_after_restart(tmp_path):
    data_dir = tmp_path / "data"
    seed = {
        "src/calc.js": "exports.amount = '1.00';\n",
        "tests/amount.test.cjs": (
            "const assert=require('node:assert/strict'); const {test}=require('node:test');"
            "test('amount string',()=>assert.equal(typeof require('../src/calc.js').amount,'string'));\n"
        ),
    }
    env = await _env(
        data_dir,
        acceptance_cmd=["node", "--test", "tests/amount.test.cjs"],
        seed=seed,
    )
    env.run.limits["orchestrator"]["max_repair_rounds"] = 1
    env.provider.queue = [
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "src/calc.js", "content": "exports.amount = 123;\n",
        }}]},
        {"done": True, "summary": "numeric amount", "files": ["src/calc.js"]},
        {"verdict": "fail", "issues": [{"text": "amount must be string", "blocking": True, "kind": "缺陷"}]},
    ]
    try:
        first = await env.bench.execute_task(env.run, "T-01")
        assert first["state"] != "done"
        assert env.provider.review_calls == 1
        task = env.run.tasks["T-01"]
        assert task["verified_repro_checks"][0]["status"] == "still_verified"
        assert task["verified_repro_checks"][0]["cmd"] == ["node", "--test", "tests/amount.test.cjs"]
        env.bench._persist_snapshot(env.run)
    finally:
        await env.bench.close()

    restarted_provider = _Provider()
    restarted = Workbench(
        Gateway(load_models(), restarted_provider), RoleRegistry(load_roles()), data_dir,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
        project_auto_push=False,
    )
    try:
        await restarted._ensure_db()
        run = restarted.runs[env.run.id]
        task = run.tasks["T-01"]
        task["state"] = "ready"
        task["repair_rounds"] = 0
        restarted_provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/calc.js", "content": "exports.amount = 456;\n",
            }}]},
            {"done": True, "summary": "still numeric", "files": ["src/calc.js"]},
        ]
        second = await restarted.execute_task(run, "T-01")
        assert second["state"] != "done"
        # No independent reviewer call on the second stuck round, no merge.
        assert restarted_provider.review_calls == 0
        assert restarted.run_directory(run) / "repo" / "src" / "calc.js" and (
            restarted.run_directory(run) / "repo" / "src" / "calc.js"
        ).read_text(encoding="utf-8").strip() == "exports.amount = '1.00';"
        assert run.tasks["T-01"]["verified_repro_checks"][0]["status"] == "still_verified"
        events = [event for event in run.events if event.get("kind") == "review.repro_rechecked"]
        assert events and events[-1]["payload"]["llm_calls"] == 0
        assert events[-1]["payload"]["short_circuited"] is True
    finally:
        await restarted.close()


async def test_broken_probe_never_executes_review_text_or_clears_required_check(tmp_path):
    marker = tmp_path / "must-not-exist"
    seed = {
        "src/calc.js": "exports.amount = 1;\n",
        "tests/amount.test.cjs": (
            "const assert=require('node:assert/strict'); const {test}=require('node:test');"
            "test('amount string',()=>assert.equal(typeof require('../src/calc.js').amount,'string'));\n"
        ),
    }
    env = await _env(
        tmp_path / "data",
        acceptance_cmd=["node", "--test", "tests/amount.test.cjs"],
        seed=seed,
    )
    env.run.limits["orchestrator"]["max_repair_rounds"] = 1
    env.provider.queue = [
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "src/calc.js", "content": "exports.amount = 999;\n",
        }}]},
        {"done": True, "summary": "wrong", "files": ["src/calc.js"]},
        {"verdict": "fail", "issues": [{
            "text": "amount contract violated", "blocking": True, "kind": "缺陷",
            "repro_command": f"touch {marker}",
            "approved_check_id": "T-01:acceptance:999",
        }]},
    ]
    try:
        await env.bench.execute_task(env.run, "T-01")
        task = env.run.tasks["T-01"]
        assert not marker.exists()
        assert task["review_issues"][0]["repro_status"] == "unverified_model_text_not_executed"
        assert "repro_status" in task["failure_context"]["issues"][0]
        assert probe_is_broken({"exit_code": None, "output": ""}) is True
        assert probe_is_broken({"exit_code": 2, "output": "SyntaxError: invalid syntax"}) is True
        assert probe_is_broken({"exit_code": 1, "output": "assertion failed"}) is False
        # Second stuck round reuses the approved failing check, never the
        # reviewer text, and never clears the check as passed.
        task["state"] = "ready"
        task["repair_rounds"] = 0
        env.provider.queue.extend([
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/calc.js", "content": "exports.amount = 1000;\n",
            }}]},
            {"done": True, "summary": "still wrong", "files": ["src/calc.js"]},
        ])
        review_before = env.provider.review_calls
        await env.bench.execute_task(env.run, "T-01")
        assert env.provider.review_calls == review_before
        assert not marker.exists()
        assert env.run.tasks["T-01"]["verified_repro_checks"][0]["status"] == "still_verified"
    finally:
        await env.bench.close()


async def test_fixed_repro_requires_independent_review_and_reverify(tmp_path):
    seed = {
        "src/calc.js": "exports.amount = '1.00';\n",
        "tests/amount.test.cjs": (
            "const assert=require('node:assert/strict'); const {test}=require('node:test');"
            "test('amount string',()=>assert.equal(typeof require('../src/calc.js').amount,'string'));\n"
        ),
    }
    env = await _env(
        tmp_path / "data",
        acceptance_cmd=["node", "--test", "tests/amount.test.cjs"],
        seed=seed,
    )
    env.run.limits["orchestrator"]["max_repair_rounds"] = 2
    env.provider.queue = [
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "src/calc.js", "content": "exports.amount = 10;\n",
        }}]},
        {"done": True, "summary": "numeric", "files": ["src/calc.js"]},
        {"verdict": "fail", "issues": [{"text": "amount must be string", "blocking": True, "kind": "缺陷"}]},
        {"tool_calls": [{"name": "write_file", "arguments": {
            "path": "src/calc.js", "content": "exports.amount = '12.34';\n",
        }}]},
        {"done": True, "summary": "fixed", "files": ["src/calc.js"]},
        {"verdict": "pass", "issues": []},
    ]
    try:
        result = await env.bench.execute_task(env.run, "T-01")
        assert result["state"] == "done"
        # Two reviews: first blocker, then after the repro disappeared normal
        # independent review was required again (never auto-cleared).
        assert env.provider.review_calls == 2
        task = env.run.tasks["T-01"]
        assert task["verified_repro_checks"] == []
        assert any(item.get("status") == "resolved" for item in task.get("verified_repro_history", []))
        assert any(e.get("kind") == "review.repro_rechecked" and e["payload"].get("resolved")
                   for e in env.run.events)
        assert any(item.get("kind") == "review" and item.get("summary") == "pass"
                   for item in task["evidence"])
    finally:
        await env.bench.close()


def test_retry_cap_survives_changed_signature_and_problem_recreation():
    run = {
        "limits": {
            "workflow_rework": {"auto_same_baseline_repair": True},
            "orchestrator": {"run_token_budget": 100000, "max_repair_rounds": 6},
        },
        "tokens_used": 0,
    }
    task = {
        "code": "T-01",
        "card": {"budget": {"max_tokens": 50000}},
        "tokens_used": 0,
        "auto_rework": None,
    }
    first = auto_rework_decision(run, task, "code_defect", "sig-a", authorized=True)
    assert first["allowed"] is True and first["count"] == 1
    # Signature/problem refresh/restart must not reset spent counts.
    restored = json.loads(json.dumps(task))
    second = auto_rework_decision(run, restored, "code_defect", "sig-b", authorized=True)
    assert second["allowed"] is True and second["count"] == 2
    restored_again = json.loads(json.dumps(restored))
    third = auto_rework_decision(run, restored_again, "code_defect", "sig-c", authorized=True)
    assert third["allowed"] is False and third["reason"] == "auto_rework_limit"
    assert restored_again["auto_rework"]["count"] == 2
    # Non-code categories and missing authorization never auto-select.
    denied_auth = auto_rework_decision(run, json.loads(json.dumps(restored_again)),
                                       "code_defect", "sig-d", authorized=False)
    assert denied_auth["reason"] == "authorization_required"
    denied_cat = auto_rework_decision(run, json.loads(json.dumps(restored_again)),
                                      "plan_gap", "sig-e", authorized=True)
    assert denied_cat["reason"] == "escalation_required"
