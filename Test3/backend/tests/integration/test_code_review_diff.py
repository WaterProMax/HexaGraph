from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from app.services import runtime as runtime_module
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workspace.gitops import commit, create_worktree


class ReviewProvider(ScriptedProvider):
    on_rejection = None

    def next_item(self, slot, messages, **kwargs):
        item = super().next_item(slot, messages, **kwargs)
        if isinstance(item, dict) and item.get("verdict") == "fail" and self.on_rejection:
            self.on_rejection()
        return item


@pytest.fixture
async def review_env(tmp_path, monkeypatch):
    provider = ReviewProvider()
    bench = Workbench(
        Gateway(load_models(), provider),
        RoleRegistry(load_roles()),
        tmp_path,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
    )
    project = bench.create_project("Review diff")
    run = bench.create_run(project["id"], "Review actual task changes")
    card = TaskCard(
        code="T-01",
        title="Task changes",
        kind="impl",
        module="M1",
        sources=["F1"],
        description="Implement the task",
        write_set=["src"],
        outputs=["src"],
        depends_on=[],
        points=1,
        priority="P0",
        role="coder",
        acceptance=[
            AcceptanceCheck(cmd=["python", "-m", "pytest", "-q"], pass_criteria="passes", from_criterion="F1"),
        ],
    )
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    bench._materialize_tasks(run)
    run.tasks[card.code]["state"] = "ready"
    repo = bench._ensure_run_repo(run)
    monkeypatch.setattr(
        runtime_module,
        "run_command",
        AsyncMock(return_value={"exit_code": 0, "output": "1 passed", "timeout": False}),
    )
    monkeypatch.setattr(bench, "_run_regression", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(bench, "_attempt_local_replan", AsyncMock(return_value=None))
    env = SimpleNamespace(bench=bench, run=run, provider=provider, repo=repo, card=card)
    try:
        yield env
    finally:
        await bench.close()


def start_worktree(env):
    task = env.run.tasks[env.card.code]
    task["skip_retry_used"] = True
    if task["state"] == "ready":
        env.bench._set_state(env.run, task, "scheduled")
    branch = env.bench._task_branch(env.run, env.card.code)
    env.bench._begin_attempt(env.run, task, env.card.code, repo=env.repo, branch=branch)
    wt = env.bench.run_directory(env.run) / "wt" / env.card.code
    create_worktree(env.repo, wt, branch)
    return wt


def review_diffs(provider):
    marker = '<资料 name="diff">\n'
    seen: list[str] = []
    for call in provider.calls:
        for message in call["messages"]:
            content = message.get("content") or ""
            if message.get("role") != "user" or marker not in content:
                continue
            body = content.split(marker, 1)[1].split("\n</资料>", 1)[0]
            if not seen or seen[-1] != body:
                seen.append(body)
            break
    return seen


async def test_reviewer_receives_added_modified_deleted_and_renamed_files(review_env):
    env = review_env
    for name in ("modify.py", "delete.py", "old.py"):
        (env.repo / "src" / name).parent.mkdir(parents=True, exist_ok=True)
        (env.repo / "src" / name).write_text(f"value = '{name}'\n", encoding="utf-8")
    commit(env.repo, "seed review fixtures")
    wt = start_worktree(env)
    (wt / "src/分类 rules.py").write_text("value = 'new content'\n", encoding="utf-8")
    commit(wt, "earlier repair commit")
    (wt / "src/modify.py").write_text("value = 'modified content'\n", encoding="utf-8")
    (wt / "src/delete.py").unlink()
    (wt / "src/old.py").rename(wt / "src/renamed.py")
    env.provider.push({"verdict": "pass", "issues": []})

    result = await env.bench._accept_review_merge(env.run, env.card.code, wt, None)

    assert result["state"] == "done"
    diff, = review_diffs(env.provider)
    assert "diff --git" in diff
    assert "+value = 'new content'" in diff
    assert "+value = 'modified content'" in diff
    assert "-value = 'delete.py'" in diff
    assert "src/old.py" in diff and "src/renamed.py" in diff


@pytest.mark.parametrize("write_again", [False, True])
async def test_retry_reviews_cumulative_changes_even_without_new_writes(review_env, write_again):
    env = review_env
    first_write = {
        "tool_calls": [
            {
                "name": "write_file",
                "arguments": {"path": "src/first.py", "content": "value = 'first task change'\n"},
            }
        ]
    }
    done = {"done": True, "summary": "task files ready", "files": ["src/first.py"]}
    env.provider.queue = [
        first_write,
        done,
        {"verdict": "fail", "issues": [{"text": "review again", "blocking": True, "kind": "缺陷"}]},
    ]
    if write_again:
        env.provider.push(
            {
                "tool_calls": [
                    {
                        "name": "write_file",
                        "arguments": {"path": "src/second.py", "content": "value = 'second task change'\n"},
                    }
                ]
            }
        )
    env.provider.queue.extend([done, {"verdict": "pass", "issues": []}])

    def advance_integration():
        (env.repo / "unrelated.py").write_text("value = 'unrelated integration change'\n", encoding="utf-8")
        commit(env.repo, "another task advanced integration")

    env.provider.on_rejection = advance_integration

    result = await env.bench.execute_task(env.run, env.card.code)

    assert result["state"] == "done"
    first, second = review_diffs(env.provider)
    assert "+value = 'first task change'" in first
    assert "+value = 'first task change'" in second
    assert "unrelated integration change" not in second
    if write_again:
        assert "+value = 'second task change'" in second
    else:
        assert "+value = 'first task change'" in second


async def test_previous_task_commit_cannot_hide_changes_outside_write_set(review_env):
    env = review_env
    wt = start_worktree(env)
    (wt / "README.md").write_text("outside approved write set\n", encoding="utf-8")
    commit(wt, "previous task attempt")
    (wt / "src").mkdir(parents=True, exist_ok=True)
    (wt / "src/allowed.py").write_text("value = 1\n", encoding="utf-8")

    result = await env.bench._accept_review_merge(env.run, env.card.code, wt, ["src/allowed.py"])

    assert result.get("kind") == "任务描述问题"
    assert "README.md" in str(env.run.tasks[env.card.code].get("last_error") or "")
    assert not review_diffs(env.provider)


async def test_unchanged_task_does_not_send_fabricated_diff_to_reviewer(review_env):
    env = review_env
    wt = start_worktree(env)

    result = await env.bench._accept_review_merge(env.run, env.card.code, wt, [])

    assert result["kind"] == "任务描述问题"
    assert env.run.tasks[env.card.code]["last_error"] == "没有真实文件产出"
    assert not env.provider.calls
