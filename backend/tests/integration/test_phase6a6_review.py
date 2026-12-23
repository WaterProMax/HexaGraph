"""Offline mutation oracle. Only fixed synthetic fixtures execute, never reviewer text."""
import json
import os
import subprocess
import sys

import pytest

from app.agents.runtime import RoleRegistry, run_tool_agent
from app.errors import BudgetExceeded, GrantRejected
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.tools.taskset import TaskToolset
from app.workspace.gitops import head_sha


CMD = ["python", "-m", "pytest", "-q", "tests/test_location.py"]
MODULE = """import os
from pathlib import Path

def location():
    dest = Path(os.environ.get('HEXAGRAPH_DATA_DIR', 'data')).resolve()
    dest.mkdir(exist_ok=True)
    return dest
"""
MUTANT = MODULE.replace("'data'", "'.'")
WEAK = """from pathlib import Path
from location import location

def test_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('HEXAGRAPH_DATA_DIR', raising=False)
    actual = location()
    assert actual.exists() and actual.is_absolute()

def test_override(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('HEXAGRAPH_DATA_DIR', 'override')
    assert location() == (tmp_path / 'override').resolve()
    assert location().is_dir()
"""
STRONG = WEAK.replace("    actual = location()", """    assert not (tmp_path / 'data').exists()
    actual = location()
    assert actual == (tmp_path / 'data').resolve()
    assert actual.is_dir()""")
DONE = {"done": True, "summary": "candidate", "files": ["location.py", CMD[-1]]}


def mutation_check(root, implementation, tests):
    (root / "tests").mkdir(parents=True)
    (root / "location.py").write_text(implementation)
    (root / CMD[-1]).write_text(tests)
    result = subprocess.run([sys.executable, *CMD[1:]], cwd=root, capture_output=True,
                            text=True, timeout=20, env={"PATH": os.environ["PATH"], "TMPDIR": str(root),
                                                       "HEXAGRAPH_DATA_DIR": str(root / "outer")})
    assert result.returncode in (0, 1), result.stdout
    assert ("2 passed" if not result.returncode else "1 failed, 1 passed") in result.stdout
    return result.returncode


def turn(*files):
    return {"tool_calls": [
        *[{"name": "write_file", "arguments": {"path": name, "content": body}} for name, body in files],
        {"name": "run_command", "arguments": {"cmd": CMD}},
    ]}


class Oracle(ScriptedProvider):
    review = ""

    def next_item(self, slot, messages, **kwargs):
        if self.queue:
            return super().next_item(slot, messages, **kwargs)
        self.review = "\n".join(m["content"] for m in messages)
        if self.detected:
            return {"verdict": "pass", "issues": []}
        return {"verdict": "fail", "issues": [{
            "blocking": True, "kind": "缺陷", "contract_ref": "F1",
            "expected": "cwd/data", "actual": "wrong existing directory survives mutation",
            "relative_path": CMD[-1], "text": "default behavior is not distinguished by the new tests",
        }]}


def setup(root, provider):
    bench = Workbench(Gateway(load_models(), provider), RoleRegistry(load_roles()), root,
                      execution_policy=ExecutionPolicy(local_execution_authorized=True), project_auto_push=False)
    run = bench.create_run(bench.create_project("offline")["id"], "review new test")
    card = TaskCard(code="T-01", title="location", kind="impl", module="M1", sources=["F1"],
                    description="F1 use override else create cwd/data", write_set=DONE["files"],
                    outputs=DONE["files"], points=1, priority="P0", role="coder",
                    acceptance=[AcceptanceCheck(cmd=CMD, pass_criteria="real tests", from_criterion="F1")])
    card.budget.max_tool_steps = 3
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    bench._materialize_tasks(run)
    return bench, run, bench._ensure_run_repo(run)


@pytest.mark.parametrize("candidate,tests", [(MODULE, WEAK), (MUTANT, WEAK), (MODULE, STRONG)],
                         ids=["correct-weak", "wrong-weak", "correct-strong"])
async def test_new_test_review(tmp_path, candidate, tests):
    old_env = os.getenv("HEXAGRAPH_DATA_DIR")
    assert mutation_check(tmp_path / "control", MODULE, tests) == 0
    detected = mutation_check(tmp_path / "mutation", MUTANT, tests) == 1
    assert detected == (tests == STRONG)
    assert os.getenv("HEXAGRAPH_DATA_DIR") == old_env
    provider = Oracle([turn(("location.py", MUTANT), (CMD[-1], STRONG)),
                       turn(("location.py", candidate), (CMD[-1], tests)), DONE])
    provider.detected = detected
    bench, run, repo = setup(tmp_path / "work", provider)
    run.limits["orchestrator"]["max_repair_rounds"] = 1
    before = head_sha(repo)
    try:
        result = await bench.execute_task(run, "T-01")
        task = run.tasks["T-01"]
        assert (result["state"] == "done") == detected, result
        assert (head_sha(repo) != before) == detected
        assert (repo / CMD[-1]).exists() == detected
        if not detected:
            assert task["repair_rounds"] == 1 and task["review_verdict"]["blocking"]
            assert task["failure_history"][-1]["stage"] == "review"
        assert len(provider.calls) == 4 and not provider.calls[-1]["tools"]
        for text in ("task_contract", "F1 use override", "new file", "actual.is_absolute()",
                     "test_override", "2 passed", "1 failed", "test_default", "新增测试", "attempt_checks"):
            assert text in provider.review
        assert not provider.calls[2]["tools"]
        assert "2 passed" in provider.calls[2]["messages"][-1]["content"]
    finally:
        await bench.close()


async def test_refusal_does_not_redispatch(tmp_path):
    provider = ScriptedProvider([turn(("location.py", MODULE), (CMD[-1], STRONG)), turn(),
                                 {"tool_calls": [{"name": "write_file", "arguments":
                                                  {"path": "location.py", "content": "oops"}}]}])
    bench, run, repo = setup(tmp_path, provider)
    before = head_sha(repo)
    try:
        result = await bench.execute_task(run, "T-01")
        assert len(provider.calls) == 3 and not provider.calls[-1]["tools"]
        assert head_sha(repo) == before and result["state"] == "needs_human"
        assert result["kind"] == "收尾阻塞"
        assert "声明" in run.tasks["T-01"]["last_error"]
    finally:
        await bench.close()


@pytest.mark.parametrize("expire", ["after_check", "late_response"])
async def test_coder_deadline_stops_new_calls_and_late_tools(tmp_path, monkeypatch, expire):
    from app.agents import runtime as agent
    from app.services import runtime as service

    class Clock:
        now = 10.

        def monotonic(self):
            return self.now

        def __getattr__(self, key):
            return getattr(real_time, key)

    real_time = agent.time
    clock = Clock()
    monkeypatch.setattr(agent, "time", clock)
    monkeypatch.setattr(service, "time", clock)
    original = TaskToolset.execute
    actions = []

    async def observe(self, name, args):
        actions.append(name)
        result = await original(self, name, args)
        if name == "run_command" and expire == "after_check":
            clock.now += 600
        return result

    class TimedProvider(ScriptedProvider):
        def next_item(self, *args, **kwargs):
            if expire == "late_response":
                clock.now += 601
            return super().next_item(*args, **kwargs)

    monkeypatch.setattr(TaskToolset, "execute", observe)
    provider = TimedProvider([turn(("location.py", MODULE), (CMD[-1], STRONG)), DONE,
                              {"verdict": "pass", "issues": []}])
    bench, run, repo = setup(tmp_path, provider)
    try:
        result = await bench.execute_task(run, "T-01")
        assert len(provider.calls) == 1
        assert actions == ([] if expire == "late_response" else ["write_file", "write_file", "run_command"])
        assert result["state"] == "needs_human" and "时间" in run.tasks["T-01"]["last_error"]
        assert not (repo / CMD[-1]).exists()
    finally:
        await bench.close()


async def test_pause_guard_runs_between_test_and_declaration(tmp_path, monkeypatch):
    import asyncio

    provider = ScriptedProvider([turn(("location.py", MODULE), (CMD[-1], STRONG)), DONE,
                                 {"verdict": "pass", "issues": []}])
    bench, run, repo = setup(tmp_path, provider)
    original = TaskToolset.__init__

    async def guard():
        if provider.calls and provider.calls[0]["messages"][-1]["role"] == "tool":
            last = json.loads(provider.calls[0]["messages"][-1]["content"])
            if last.get("exit_code") == 0:
                raise asyncio.CancelledError()

    def install_guard(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.authorize = guard

    monkeypatch.setattr(TaskToolset, "__init__", install_guard)
    try:
        with pytest.raises(asyncio.CancelledError):
            await bench.execute_task(run, "T-01")
        assert len(provider.calls) == 1
        assert not (repo / CMD[-1]).exists()
    finally:
        await bench.close()


async def test_review_after_continuation_includes_same_baseline_failure(tmp_path):
    provider = Oracle([turn(("location.py", MUTANT), (CMD[-1], STRONG)),
                       {"tool_calls": [{"name": "list_dir", "arguments": {"path": "."}}]},
                       turn((CMD[-1], WEAK)), turn(), DONE])
    provider.detected = mutation_check(tmp_path / "mutation", MUTANT, WEAK) == 1
    bench, run, repo = setup(tmp_path / "work", provider)
    run.limits["orchestrator"]["max_repair_rounds"] = 2
    try:
        await bench.execute_task(run, "T-01")
        task = run.tasks["T-01"]
        assert len(provider.calls) == 6 and not (repo / CMD[-1]).exists()
        assert task["failure_history"][-1]["stage"] == "review"
        assert "historical_failure" in provider.review and "1 failed" in provider.review
        assert "2 passed" in provider.review
        old = task["attempt_history"][0]
        old.pop("attempt_checks")
        data = bench._review_visible_inputs(run, "T-01", TaskCard.model_validate(task["card"]), task, "", "")
        assert "exit=1;" in str(data["test_results"]["historical_failure"])
        task["attempt"]["baseline_hashes"] = {"PLAN": "other"}
        data = bench._review_visible_inputs(run, "T-01", TaskCard.model_validate(task["card"]), task, "", "")
        assert not data["test_results"].get("historical_failure")
    finally:
        await bench.close()


async def test_step_limit_without_evidence_reports_stall(tmp_path):
    provider = ScriptedProvider([{"tool_calls": [{"name": "list_dir", "arguments": {"path": "."}}]}] * 3)
    bench, run, repo = setup(tmp_path, provider)
    try:
        result = await bench.execute_task(run, "T-01")
        task = run.tasks["T-01"]
        assert len(provider.calls) == 3 and result["kind"] == "工具步数耗尽"
        assert task["step_limit_checkpoint"]["reason"] == "no_verifiable_progress"
        assert task["step_limit_checkpoint"]["progress"]["repeats"] == 2
    finally:
        await bench.close()


@pytest.mark.parametrize("block", ["auth", "budget"])
async def test_closeout_still_needs_admission(tmp_path, block):
    provider = ScriptedProvider([turn(("location.py", MODULE), (CMD[-1], STRONG)), DONE])
    bench, run, repo = setup(tmp_path, provider)
    task = run.tasks["T-01"]
    tools = TaskToolset(repo, DONE["files"], whitelist=["python -m pytest"], timeout=20,
                        env_allow=["PATH"], truncate=8000)

    async def guard():
        if provider.calls:
            if block == "auth":
                bench.execution_policy = ExecutionPolicy(local_execution_authorized=False)
            else:
                run.limits["orchestrator"]["run_token_budget"] = 1

    try:
        with pytest.raises(GrantRejected if block == "auth" else BudgetExceeded):
            with bench._usage_scope(run, task):
                await run_tool_agent("coder", {"task_card": task["card"]}, tools, registry=bench.registry,
                                     gateway=bench.gateway, before_step=guard, max_steps=2)
        assert len(provider.calls) == 1
        assert json.loads(provider.calls[0]["messages"][-1]["content"])["exit_code"] == 0
    finally:
        await bench.close()
