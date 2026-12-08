from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.run_profile import PROFILE_GRANTED
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.orchestrator.replan import validate_local_replan
from app.schemas.common import AcceptanceCheck, TaskReplanDecision
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles


def _card(**kwargs) -> TaskCard:
    data = {
        "code": "T01",
        "title": "页面",
        "kind": "impl",
        "module": "M1",
        "sources": ["F1"],
        "description": "实现页面",
        "write_set": ["src/app.py"],
        "outputs": ["src/app.py"],
        "acceptance": [AcceptanceCheck(cmd=["python", "-m", "pytest", "-q"], pass_criteria="ok", from_criterion="F1")],
        "depends_on": [],
        "points": 2,
        "priority": "P0",
        "role": "coder",
    }
    data.update(kwargs)
    return TaskCard.model_validate(data)


def _validate(decision: TaskReplanDecision, original: TaskCard, tasks: list, tmp_path: Path, running: set[str] | None = None):
    return validate_local_replan(
        decision,
        original=original,
        all_tasks=tasks,
        repo_root=tmp_path,
        running_codes=running or set(),
    )


def test_expand_write_set_adds_path_and_keeps_acceptance(tmp_path: Path) -> None:
    original = _card()
    tasks = [{"state": "running", "card": original.model_dump()}]
    ok, errors, cards = _validate(
        TaskReplanDecision(action="expand_write_set", reason="漏了页面", add_write_paths=["pages/home.tsx"]),
        original,
        tasks,
        tmp_path,
    )
    assert ok, errors
    updated = next(card for card in cards if card.code == "T01")
    assert updated.write_set == ["src/app.py", "pages/home.tsx"]
    assert updated.acceptance[0].cmd[0] == "python"


def test_split_task_covers_sources_and_retargets_downstream(tmp_path: Path) -> None:
    original = _card(sources=["F1", "F2"], write_set=["src/a.py", "src/b.py"])
    downstream = _card(code="T03", title="下游", write_set=["src/c.py"], depends_on=["T01"], sources=["F3"])
    decision = TaskReplanDecision(
        action="split_task",
        reason="太大",
        subtasks=[
            {
                "code": "T01A",
                "title": "前半",
                "sources": ["F1"],
                "write_set": ["src/a.py"],
                "outputs": ["src/a.py"],
                "points": 1,
            },
            {
                "code": "T01B",
                "title": "后半",
                "sources": ["F2"],
                "write_set": ["src/b.py"],
                "outputs": ["src/b.py"],
                "points": 1,
            },
        ],
    )
    ok, errors, cards = _validate(
        decision,
        original,
        [
            {"state": "running", "card": original.model_dump()},
            {"state": "ready", "card": downstream.model_dump()},
        ],
        tmp_path,
    )
    assert ok, errors
    by_code = {card.code: card for card in cards}
    assert "T01A" in by_code and "T01B" in by_code
    assert by_code["T01B"].depends_on[0] == "T01A" or "T01A" in by_code["T01B"].depends_on
    assert by_code["T03"].depends_on == ["T01B"]
    assert set(by_code["T01A"].sources + by_code["T01B"].sources) >= {"F1", "F2"}


def test_path_traversal_and_git_paths_are_rejected(tmp_path: Path) -> None:
    original = _card()
    tasks = [{"state": "ready", "card": original.model_dump()}]
    for raw in ("../secrets.txt", ".git/config", "/etc/passwd"):
        ok, errors, cards = _validate(
            TaskReplanDecision(action="expand_write_set", add_write_paths=[raw]),
            original,
            tasks,
            tmp_path,
        )
        assert ok is False, raw
        assert errors
        assert cards == []


def test_done_tasks_are_not_modified(tmp_path: Path) -> None:
    done = _card(code="T00", write_set=["done.py"], outputs=["done.py"])
    ok, errors, cards = _validate(
        TaskReplanDecision(action="rewrite_task", updated_card={"title": "改掉已完成任务", "description": "不行"}),
        done,
        [{"state": "done", "card": done.model_dump()}],
        tmp_path,
    )
    assert ok is False
    assert cards == []
    assert any("已完成" in item for item in errors)

    original = _card(sources=["F1", "F2"])
    finished = _card(code="T09", depends_on=["T01"], write_set=["other.py"], sources=["F9"])
    ok, errors, cards = _validate(
        TaskReplanDecision(
            action="split_task",
            subtasks=[
                {"code": "T01A", "title": "前半", "sources": ["F1"], "write_set": ["src/a.py"], "points": 1},
                {"code": "T01B", "title": "后半", "sources": ["F2"], "write_set": ["src/b.py"], "points": 1},
            ],
        ),
        original,
        [
            {"state": "running", "card": original.model_dump()},
            {"state": "done", "card": finished.model_dump()},
        ],
        tmp_path,
    )
    assert ok is False
    assert cards == []
    assert any("T09" in item for item in errors)


def test_split_rejects_a_code_owned_by_another_unfinished_task(tmp_path: Path) -> None:
    original = _card(sources=["F1", "F2"], write_set=["src/a.py", "src/b.py"])
    other = _card(code="T02", title="别的任务", write_set=["src/c.py"], outputs=["src/c.py"], sources=["F3"])
    ok, errors, cards = _validate(
        TaskReplanDecision(
            action="split_task",
            subtasks=[
                {"code": "T02", "title": "抢走编号", "sources": ["F1"], "write_set": ["src/a.py"], "points": 1},
                {"code": "T01B", "title": "后半", "sources": ["F2"], "write_set": ["src/b.py"], "points": 1},
            ],
        ),
        original,
        [
            {"state": "running", "card": original.model_dump()},
            {"state": "ready", "card": other.model_dump()},
        ],
        tmp_path,
    )
    assert ok is False
    assert cards == []
    assert any("T02" in item and "冲突" in item for item in errors)


def test_write_set_overlap_adds_dependency(tmp_path: Path) -> None:
    original = _card(write_set=["src/app.py"])
    other = _card(code="T02", title="别的任务", write_set=["pages/home.tsx"], outputs=["pages/home.tsx"])
    ok, errors, cards = _validate(
        TaskReplanDecision(action="expand_write_set", add_write_paths=["pages/home.tsx"]),
        original,
        [
            {"state": "ready", "card": original.model_dump()},
            {"state": "ready", "card": other.model_dump()},
        ],
        tmp_path,
    )
    assert ok, errors
    updated = next(card for card in cards if card.code == "T01")
    assert "T02" in updated.depends_on


def test_cycle_against_running_task_is_rejected(tmp_path: Path) -> None:
    original = _card(write_set=["src/new.py"])
    running = _card(code="T02", title="正在写", write_set=["src/app.py"], depends_on=["T01"])
    ok, errors, cards = _validate(
        TaskReplanDecision(action="expand_write_set", add_write_paths=["src/app.py"]),
        original,
        [
            {"state": "running", "card": original.model_dump()},
            {"state": "running", "card": running.model_dump()},
        ],
        tmp_path,
        running={"T02"},
    )
    assert ok is False
    assert cards == []
    assert errors


@pytest.mark.asyncio
async def test_execute_does_not_start_when_a_dependency_is_still_running(tmp_path: Path) -> None:
    from app.execution.simulation import ExecutionPolicy

    provider = ScriptedProvider([{"done": True, "summary": "不应该运行", "files": []}])
    bench = Workbench(
        Gateway(load_models(), provider),
        RoleRegistry(load_roles()),
        tmp_path,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
    )
    project = bench.create_project("replan")
    run = bench.create_run(project["id"], "idea")
    first = _card(depends_on=["T02"])
    second = _card(code="T02", title="正在写", write_set=["other.py"], outputs=["other.py"])
    run.artifacts["plan"] = TaskGraph(tasks=[first, second]).model_dump()
    bench._materialize_tasks(run)
    run.tasks["T02"]["state"] = "running"
    run.tasks["T01"]["state"] = "ready"
    result = await bench.execute_task(run, "T01")
    assert result.get("waiting_on") == ["T02"]
    assert provider.calls == []
    assert run.tasks["T01"]["state"] != "done"
    await bench.close()


@pytest.mark.asyncio
async def test_granted_profile_does_not_call_replanner(tmp_path: Path) -> None:
    provider = ScriptedProvider([
        {"action": "expand_write_set", "reason": "不应该被调用", "add_write_paths": ["extra.py"]},
    ])
    bench = Workbench(Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path)
    project = bench.create_project("replan")
    run = bench.create_run(project["id"], "idea")
    card = _card()
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    bench._materialize_tasks(run)
    run.tasks[card.code]["state"] = "running"
    run.execution_profile = PROFILE_GRANTED
    result = await bench._attempt_local_replan(
        run,
        run.tasks[card.code],
        card,
        wt=tmp_path,
        reason_kind="write_set_mismatch",
        denied_paths=["extra.py"],
        error_text="写集外",
    )
    assert result is None
    assert provider.calls == []
    assert "extra.py" not in run.tasks[card.code]["card"]["write_set"]
    await bench.close()
