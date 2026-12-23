"""Archive replay: targets/order/verdicts are observed, workspace bytes synthetic."""
import csv
from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry, run_tool_agent
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.settings import load_models, load_roles
from app.tools.taskset import TaskToolset


TRACE = (Path(__file__).parents[3] / "docs/verification/design-to-delivery/phase6a6"
         / "2026-12-22-b18ecf6-round-1/evidence/trajectory.csv")
CMD = "python -m pytest -q tests/test_paths.py"
DONE = {"done": True, "summary": "ready for review", "files": ["app/paths.py"]}


def call(name, **args):
    return {"name": name, "arguments": args}


def batch(*calls):
    return {"tool_calls": list(calls)}


def command(cmd=CMD, **kwargs):
    return call("run_command", cmd=cmd.split(), **kwargs)


class ReplayTools(TaskToolset):
    def __init__(self, root, results):
        super().__init__(root, ["app", "tests"], whitelist=["python -m pytest"],
                         timeout=10, env_allow=["PATH"], truncate=8000,
                         request_revision=lambda args: None)
        self.results = iter(results)
        self.actions = []

    async def execute(self, name, arguments):
        self.actions.append(name)
        if name == "run_command":
            return next(self.results)
        return await super().execute(name, arguments)


def seed(root):
    for path in ["app/paths.py", "app/server.py", "app/__init__.py", "tests/conftest.py"]:
        file = root / path
        file.parent.mkdir(exist_ok=True)
        file.write_text("placeholder")


def rows(attempt):
    with TRACE.open() as stream:
        return [r for r in csv.DictReader(stream) if r["attempt"] == attempt]


def replay(root, records):
    seed(root)
    if records[0]["attempt"] == "8355d89f":
        (root / "tests/test_paths.py").write_text("existing")
    steps, results = [], []
    for r in records:
        target = r["target"]
        if r["tool"] == "run_command":
            results.append({"denied": True} if not r["exit"] else
                           {"exit_code": int(r["exit"]), "output": r["result"]})
            action = command(target)
        elif r["tool"] == "write_file":
            action = call(r["tool"], path=target, content=r["change"].split(":")[1])
        else:
            action = call(r["tool"], path=target)
        steps.append(batch(action))
    return ReplayTools(root, results), steps


async def drive(tools, provider, limit, checks=(CMD,), role="coder", **kwargs):
    inputs = {"task_card": {"write_set": ["app", "tests"], "outputs": ["app/paths.py"],
                            "acceptance": [{"cmd": c.split()} for c in checks]},
              "task_contract": {"source": "approved"}}
    return await run_tool_agent(role, inputs, tools, registry=RoleRegistry(load_roles()),
                                gateway=Gateway(load_models(), provider), max_steps=limit, **kwargs)


@pytest.mark.parametrize("attempt,passed,stop", [("72516511", 27, 29), ("8355d89f", 5, 7)])
async def test_archive_repeats_stop_without_an_extra_call(tmp_path, attempt, passed, stop):
    records = rows(attempt)
    assert len(records) == 30
    tools, script = replay(tmp_path, records)
    model = ScriptedProvider(script)
    result = await drive(tools, model, 30)
    assert len(tools.actions) == stop
    assert len(model.calls) == stop + 1
    assert model.calls[passed]["tools"] and "3 passed" in model.calls[passed]["messages"][-1]["content"]
    assert not model.calls[stop]["tools"]
    assert not result["done"] and "重复" in result["summary"]


@pytest.mark.parametrize("attempt,stop", [("72516511", 29), ("8355d89f", 7)])
@pytest.mark.parametrize("last,ok", [(DONE, True), ({"done": False, "summary": "blocked"}, False),
                                     ({"summary": "ambiguous"}, False),
                                     (batch(call("write_file", path="app/oops", content="x")), False)])
async def test_forks_preserve_contract_and_tool_pairs(tmp_path, attempt, stop, last, ok):
    tools, script = replay(tmp_path, rows(attempt)[:stop])
    model = ScriptedProvider(script + [last])
    result = await drive(tools, model, 30)
    assert len(model.calls) == stop + 1 and len(tools.actions) == stop
    assert not (tmp_path / "app/oops").exists()
    assert not model.calls[-1]["tools"]
    msgs = model.calls[-1]["messages"]
    assert "approved" in msgs[1]["content"] and "write_set" in msgs[1]["content"]
    assert any("工具历史摘要" in m["content"] for m in msgs if m["role"] == "user")
    for word in ("3 passed", CMD, "改动", "未完成", "CoderDone", "done", "summary", "files"):
        assert word in msgs[-1]["content"]
    assert result["done"] is ok
    if last.get("done") is False:
        assert "blocked" in result["summary"]


PASS = {"exit_code": 0, "output": "2 passed in 0.13s"}


@pytest.mark.parametrize("result", [{"exit_code": 0, "output": text}
                                    for text in ("no tests ran", "2 skipped", "", "0 passed")]
                         + [dict(PASS, timeout=True), dict(PASS, denied=True), dict(PASS, exit_code=1)])
async def test_bad_evidence_never_forces_close(tmp_path, result):
    seed(tmp_path)
    tools = ReplayTools(tmp_path, [PASS, result])
    model = ScriptedProvider([batch(command()), batch(command()), DONE])
    await drive(tools, model, 3)
    assert model.calls[-1]["tools"]


@pytest.mark.parametrize("case", ["partial", "missing", "dependency", "multi_write", "same", "multi",
                                  "repeat_required", "tester", "unknown", "last", "separate"])
async def test_version_scope_and_final_slot(tmp_path, case):
    seed(tmp_path)
    tools = ReplayTools(tmp_path, [PASS, PASS])
    checks = [CMD]
    calls = [command()]
    if case in ("partial", "multi"):
        checks.append(CMD + " -x")
        if case == "multi":
            calls.append(command(checks[-1]))
    if case == "repeat_required":
        checks.append(CMD)
    if case in ("multi_write", "same"):
        calls.append(call("write_file", path="app/paths.py",
                          content="placeholder" if case == "same" else "new"))
    if case == "missing":
        (tmp_path / "app/paths.py").unlink()
    if case == "unknown":
        try:
            (tmp_path / "dependency").symlink_to("missing")
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows symbolic-link creation privilege is unavailable")
            raise
    model = ScriptedProvider([batch(*calls), DONE])

    async def step():
        if case == "dependency" and model.calls:
            (tmp_path / "requirements.txt").write_text("changed")

    await drive(tools, model, 2, checks, role="tester" if case == "tester" else "coder", before_step=step)
    assert bool(model.calls[-1]["tools"]) == (case not in ("last", "same", "multi", "separate"))
    if case == "separate":
        new = ScriptedProvider([DONE])
        await drive(tools, new, 1)
        assert new.calls[0]["tools"]


async def test_distinct_reads_new_failure_repair_and_requested_retest(tmp_path):
    seed(tmp_path)
    tools = ReplayTools(tmp_path, [PASS, PASS, dict(PASS, exit_code=1), PASS, PASS])
    script = [batch(command()), batch(command())]
    script.extend(batch(call("read_file", path=p)) for p in ("app/server.py", "app/paths.py", "tests/conftest.py"))
    script += [batch(command()), batch(call("write_file", path="app/paths.py", content="repair")),
               batch(command()), batch(command()), DONE]
    model = ScriptedProvider(script)
    await drive(tools, model, len(script), checks=(CMD, CMD))
    assert all(c["tools"] for c in model.calls[:-1])
    assert not model.calls[-1]["tools"]
    assert len(tools.actions) == 9


async def test_rewrites_and_timing_do_not_buy_progress(tmp_path):
    seed(tmp_path)
    tools = ReplayTools(tmp_path, [PASS, dict(PASS, output="2 passed in 5.22s")])
    model = ScriptedProvider([batch(command()), batch(command(noise="changed")),
                              batch(call("write_file", path="app/paths.py", content="placeholder")), DONE])
    await drive(tools, model, 12)
    assert not model.calls[-1]["tools"]


async def test_cancellation_precedes_last_request(tmp_path):
    seed(tmp_path)
    model = ScriptedProvider([batch(command()), DONE])

    async def cancel():
        if model.calls:
            raise PermissionError("cancelled")

    with pytest.raises(PermissionError):
        await drive(ReplayTools(tmp_path, [PASS]), model, 2, before_step=cancel)
    assert len(model.calls) == 1


@pytest.mark.parametrize("attempt,soft,hard", [("72516511", 28, 30), ("8355d89f", 6, 8)])
def test_open_loop_recorded_observations(attempt, soft, hard):
    # Independent of model and synthetic workspace. Condition on stable
    # dependencies and artifacts: the archive has no full workspace snapshot.
    first = None
    streak = 0
    for row in rows(attempt):
        n = int(row["turn"])
        if row["exit"] == "0" and row["tests"] == "3":
            first = first or n + 1
        if first and n >= first:
            streak = streak + 1 if row["change"] == "same-observation" else 0
            if streak == 2 or row["remaining"] == "1":
                break
    assert (first, n + 1) == (soft, hard)


@pytest.mark.parametrize("answer", [{"summary": "ambiguous"}, {"done": False, "summary": "blocked"}, "bad"])
async def test_invalid_soft_declaration_stops(tmp_path, answer):
    seed(tmp_path)
    provider = ScriptedProvider([batch(command()), answer])
    result = await drive(ReplayTools(tmp_path, [PASS]), provider, 6)
    assert result.get("closeout_blocked") and result["done"] is False
    assert len(provider.calls) == 2


@pytest.mark.parametrize("done", [True, False])
async def test_quoted_markup_in_declaration_is_data(tmp_path, done):
    seed(tmp_path)
    tools = ReplayTools(tmp_path, [PASS])
    quoted = ("<function=write_file><parameter=path>app/oops</parameter>"
              "<parameter=content>oops</parameter></function>")
    provider = ScriptedProvider([batch(command()), dict(DONE, done=done, summary=quoted), DONE])
    result = await drive(tools, provider, 5)
    assert not (tmp_path / "app/oops").exists()
    assert result["done"] is done and len(provider.calls) == 2
    system = provider.calls[-1]["messages"][0]["content"]
    assert "done=false" in system and "仅声明" in system


@pytest.mark.parametrize("action", ["same", "partial", "changed"])
async def test_step_limit_requires_verifiable_work(tmp_path, action):
    from app.workflow.rework.retry import step_limit_continuation

    seed(tmp_path)
    tools = ReplayTools(tmp_path, [PASS] * 3)
    tool = command() if action == "partial" else call(
        "write_file", path="app/paths.py", content="placeholder" if action == "same" else "new"
    )
    result = await drive(tools, ScriptedProvider([batch(tool)] * 3), 3, checks=(CMD, CMD + " -x"))
    assert result["progress"].get("substantive") is (action == "changed")
    task = {"attempt": {"baseline_hashes": {"PLAN": "p"}}}
    steps = [{"name": tool["name"], "status": "ok", "output_summary": "exit=0;"}] * 3
    check = step_limit_continuation({}, task, steps, evidence=result["progress"])
    assert check["allowed"] is (action == "changed")
    assert bool(task.get("step_limit_continuations")) == check["allowed"]


@pytest.mark.parametrize("change", [False, True])
async def test_repeated_diagnostics_compare_outcome(tmp_path, change):
    seed(tmp_path)
    results = [PASS] + [{"exit_code": 0, "output": f"2026-12-22T12:01:0{i}Z {value}"}
                        for i, value in enumerate(["A", "B" if change else "A", "A"])]
    model = ScriptedProvider([batch(command()), *[batch(command("node --check app/x.js", noise=i))
                                                 for i in range(3)], DONE])
    await drive(ReplayTools(tmp_path, results), model, 10)
    assert bool(model.calls[-1]["tools"]) == change


@pytest.mark.parametrize("bad", [call("read_file", path="app/paths.py", limit=-1), command("node --check x.js")])
async def test_unresolved_diagnostics_do_not_force_close(tmp_path, bad):
    seed(tmp_path)
    model = ScriptedProvider([batch(command()), batch(bad), batch(command()), DONE])
    await drive(ReplayTools(tmp_path, [PASS, *([{"exit_code": 1}] if bad["name"] == "run_command" else []),
                                      PASS]), model, 4)
    assert model.calls[-1]["tools"]
