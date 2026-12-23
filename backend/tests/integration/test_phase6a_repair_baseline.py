"""Phase 6A A2: retained failed work must never rewrite the trusted baseline."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.repair_baseline import (
    apply_upstream_sync,
    cleanup_attempt_temp,
    compute_upstream_sync_plan,
    prepare_task_baseline,
    verify_task_baseline,
)
from app.execution.scope_paths import path_in_scope
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from app.services import runtime as runtime_module
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workspace.gitops import commit, create_worktree, head_sha, init_repo_sync


def _tests_text(test_count: int, assert_count: int) -> str:
    counts = [1] * test_count
    for index in range(assert_count - test_count):
        counts[index % test_count] += 1
    blocks = []
    for index, count in enumerate(counts):
        lines = [f"def test_case_{index}():", f"    value = {index}"]
        lines.extend(f"    assert value >= {n}" for n in range(count))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


class _Provider(ScriptedProvider):
    def __init__(self) -> None:
        super().__init__()
        self.review_calls = 0

    def next_item(self, slot, messages, **kwargs):
        item = super().next_item(slot, messages, **kwargs)
        if isinstance(item, dict) and "verdict" in item:
            self.review_calls += 1
        return item


async def _env(tmp_path: Path, monkeypatch, *, write_set: list[str] | None = None):
    provider = _Provider()
    bench = Workbench(
        Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
    )
    project = bench.create_project("phase6a-baseline")
    run = bench.create_run(project["id"], "retained baseline scenario")
    card = TaskCard(
        code="T-01", title="Task changes", kind="impl", module="M1", sources=["F1"],
        description="Implement the task", write_set=write_set or ["src", "tests"],
        outputs=["src/calc.py"], depends_on=[], points=1, priority="P0", role="coder",
        acceptance=[AcceptanceCheck(
            cmd=["python", "-m", "pytest", "-q"], pass_criteria="passes", from_criterion="F1",
        )],
    )
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    bench._materialize_tasks(run)
    repo = bench._ensure_run_repo(run)
    monkeypatch.setattr(runtime_module, "run_command", AsyncMock(return_value={
        "exit_code": 0, "output": "9 passed", "timeout": False,
    }))
    monkeypatch.setattr(bench, "_run_regression", AsyncMock(return_value={"ok": True}))
    return SimpleNamespace(bench=bench, run=run, provider=provider, repo=repo, card=card)


async def _close(env) -> None:
    await env.bench.close()


async def test_rejected_test_edit_never_becomes_next_baseline(tmp_path, monkeypatch):
    env = await _env(tmp_path, monkeypatch)
    try:
        original = _tests_text(8, 27)
        candidate = _tests_text(9, 26)
        (env.repo / "tests").mkdir(parents=True, exist_ok=True)
        (env.repo / "tests" / "test_app.py").write_text(original, encoding="utf-8")
        commit(env.repo, "seed original tests")
        integration_before = head_sha(env.repo)
        env.run.limits["orchestrator"]["max_repair_rounds"] = 1
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/calc.py", "content": "VALUE = 1\n",
            }}]},
            {"done": True, "summary": "implementation only", "files": ["src/calc.py"]},
            {"verdict": "fail", "issues": [{
                "text": "实现未满足接口契约", "blocking": True, "kind": "缺陷",
            }]},
        ]

        first = await env.bench.execute_task(env.run, "T-01")
        assert first["state"] != "done"
        assert env.provider.review_calls == 1
        assert head_sha(env.repo) == integration_before
        task = env.run.tasks["T-01"]
        attempt = task["attempt"]
        manifest_path = Path(attempt["baseline_manifest"])
        manifest_before = json.loads(manifest_path.read_text(encoding="utf-8"))
        snapshot = Path(attempt["diff_baseline"])
        assert (snapshot / "tests" / "test_app.py").read_text(encoding="utf-8") == original
        wt = Path(attempt["worktree"])

        # Rework weakens assertions (9 tests/26 assertions vs approved 8/27).
        # It is rejected by the diff gate and never becomes the next baseline.
        task["state"] = "ready"
        task["repair_rounds"] = 0
        env.provider.queue.extend([
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "tests/test_app.py", "content": candidate,
            }}]},
            {"done": True, "summary": "weakened tests", "files": ["tests/test_app.py"]},
        ])
        second = await env.bench.execute_task(env.run, "T-01")
        assert second["state"] != "done"
        assert "test-weakened" in task["last_error"]
        assert "tests/test_app.py" in task["last_error"]
        assert env.provider.review_calls == 1
        assert head_sha(env.repo) == integration_before
        manifest_after = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest_after["entries"] == manifest_before["entries"]
        assert manifest_after["created_at"] == manifest_before["created_at"]
        assert manifest_after["source_attempt"] == manifest_before["source_attempt"]

        # Even after the rejected edit sits committed on the retained branch
        # (historical candidate), a subsequent retry with the same 9/26 file
        # remains rejected instead of matching a newly rebased baseline.
        commit(wt, "historical rejected test edit")
        task["state"] = "ready"
        task["repair_rounds"] = 0
        env.provider.queue.extend([
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "tests/test_app.py", "content": candidate,
            }}]},
            {"done": True, "summary": "same weakened tests", "files": ["tests/test_app.py"]},
        ])
        third = await env.bench.execute_task(env.run, "T-01")
        assert third["state"] != "done"
        assert "test-weakened" in task["last_error"]
        assert env.provider.review_calls == 1
        assert head_sha(env.repo) == integration_before
        manifest_after_third = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest_after_third["entries"] == manifest_before["entries"]
        assert manifest_after_third["created_at"] == manifest_before["created_at"]
        assert (snapshot / "tests" / "test_app.py").read_text(encoding="utf-8") == original
    finally:
        await _close(env)


async def test_committed_escape_stays_blocked_after_retry_and_restart(tmp_path, monkeypatch):
    env = await _env(tmp_path, monkeypatch, write_set=["src"])
    try:
        (env.repo / "src").mkdir(parents=True, exist_ok=True)
        (env.repo / "src" / "base.py").write_text("VALUE = 1\n", encoding="utf-8")
        (env.repo / "README.md").write_text("original docs\n", encoding="utf-8")
        commit(env.repo, "seed repo")
        integration_before = head_sha(env.repo)
        env.run.limits["orchestrator"]["max_repair_rounds"] = 1
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/a.py", "content": "VALUE = 2\n",
            }}]},
            {"done": True, "summary": "first attempt", "files": ["src/a.py"]},
            {"verdict": "fail", "issues": [{"text": "先拒绝一次", "blocking": True, "kind": "缺陷"}]},
        ]
        first = await env.bench.execute_task(env.run, "T-01")
        assert first["state"] != "done"
        task = env.run.tasks["T-01"]
        wt = Path(task["attempt"]["worktree"])
        (wt / "README.md").write_text("escaped out-of-scope edit\n", encoding="utf-8")
        commit(wt, "historical out-of-scope commit")
        env.bench._persist_snapshot(env.run)

        provider2 = _Provider()
        provider2.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/a.py", "content": "VALUE = 3\n",
            }}]},
            {"done": True, "summary": "retry after restart", "files": ["src/a.py"]},
        ]
        bench2 = Workbench(
            Gateway(load_models(), provider2), RoleRegistry(load_roles()), tmp_path,
            execution_policy=ExecutionPolicy(local_execution_authorized=True),
        )
        try:
            run2 = bench2.runs[env.run.id]
            monkeypatch.setattr(bench2, "_run_regression", AsyncMock(return_value={"ok": True}))
            task2 = run2.tasks["T-01"]
            task2["state"] = "ready"
            task2["repair_rounds"] = 0
            result = await bench2.execute_task(run2, "T-01")
            assert result["state"] != "done"
            assert "README.md" in task2["last_error"]
            assert "outside-write-set" in task2["last_error"]
            assert head_sha(env.repo) == integration_before
            manifest = verify_task_baseline(
                run_dir=bench2.run_directory(run2),
                run_id=run2.id,
                code="T-01",
                approved_baseline_hashes=dict(run2.approved_baseline_hashes),
                write_set=list(run2.tasks["T-01"]["card"]["write_set"]),
                integration_sha=str(task2["attempt"]["integration_ref_sha"]),
            )
            snapshot = Path(manifest["baseline_path"])
            assert (snapshot / "README.md").read_text(encoding="utf-8") == "original docs\n"
        finally:
            await bench2.close()
    finally:
        await _close(env)


async def test_authorized_plan_transition_rebinds_without_rebuilding_trusted_snapshot(tmp_path):
    repo = tmp_path / "repo"
    init_repo_sync(repo, {"src/owned.py": "v1\n"})
    old_sha = head_sha(repo)
    wt = tmp_path / "wt"
    create_worktree(repo, wt, "task/T-01")
    run_dir = tmp_path / "run"
    old_hashes = {"SPEC": "spec", "DESIGN": "design", "PLAN": "a" * 64}
    new_hashes = {"SPEC": "spec", "DESIGN": "design", "PLAN": "b" * 64}
    task = {"attempt": {"attempt_id": "attempt-1"}}
    first = prepare_task_baseline(
        run_dir=run_dir, run_id="run-1", code="T-01", task=task,
        approved_baseline_hashes=old_hashes, write_set=["src"],
        wt=wt, integration_sha=old_sha,
    )
    created = json.loads(Path(first["manifest_path"]).read_text(encoding="utf-8"))["created_at"]
    with pytest.raises(Exception) as rejected:
        prepare_task_baseline(
            run_dir=run_dir, run_id="run-1", code="T-01", task=task,
            approved_baseline_hashes=new_hashes, write_set=["src", "tests/test_new.py"],
            wt=wt, integration_sha=old_sha,
        )
    assert getattr(rejected.value, "reason", "") == "baseline_version_mismatch"
    rebound = prepare_task_baseline(
        run_dir=run_dir, run_id="run-1", code="T-01", task=task,
        approved_baseline_hashes=new_hashes, write_set=["src", "tests/test_new.py"],
        wt=wt, integration_sha=old_sha,
        allow_plan_transition=lambda source, write_set: (
            {"candidate_ids": ["C"]} if source == old_hashes and write_set == ["src"] else None
        ),
    )
    assert rebound["approved_baseline_hashes"] == new_hashes
    assert rebound["write_set"] == ["src", "tests/test_new.py"]
    assert rebound["baseline_path"] == first["baseline_path"]
    assert rebound["created_at"] == created
    assert rebound["entries"] == first["entries"]
    assert rebound["plan_transitions"][-1]["from_hashes"] == old_hashes
    assert rebound["plan_transitions"][-1]["to_hashes"] == new_hashes
    assert rebound["plan_transitions"][-1]["candidate_ids"] == ["C"]
    assert (Path(rebound["baseline_path"]) / "src/owned.py").read_text(encoding="utf-8") == "v1\n"


async def test_sync_preserves_local_delete_and_only_updates_trusted_paths(tmp_path):
    repo = tmp_path / "repo"
    init_repo_sync(repo, {
        "docs/trusted.md": "v1\n",
        "docs/removed.md": "old\n",
        "docs/worker_deleted.md": "v1\n",
        "docs/worker_edited.md": "v1\n",
        "src/owned.py": "v1\n",
    })
    old_sha = head_sha(repo)
    wt = tmp_path / "wt"
    create_worktree(repo, wt, "task/T-01")
    run_dir = tmp_path / "run"
    task = {"attempt": {"attempt_id": "attempt-1"}}
    prepare_task_baseline(
        run_dir=run_dir, run_id="run-1", code="T-01", task=task,
        approved_baseline_hashes={"PLAN": "h" * 64}, write_set=["src"],
        wt=wt, integration_sha=old_sha,
    )
    # Worker changes/deletions stay local and must never be overwritten.
    (wt / "docs/worker_deleted.md").unlink()
    (wt / "docs/worker_edited.md").write_text("worker\n", encoding="utf-8")
    (wt / "src/owned.py").write_text("worker-owned\n", encoding="utf-8")
    # Upstream advances on the same paths and a new path.
    (repo / "docs/trusted.md").write_text("v2\n", encoding="utf-8")
    (repo / "docs/removed.md").unlink()
    (repo / "docs/worker_deleted.md").write_text("upstream-change\n", encoding="utf-8")
    (repo / "docs/new.md").write_text("new\n", encoding="utf-8")
    (repo / "src/owned.py").write_text("upstream-owned\n", encoding="utf-8")
    commit(repo, "upstream advance")
    new_sha = head_sha(repo)

    plan = compute_upstream_sync_plan(
        run_dir=run_dir, code="T-01", wt=wt, new_integration_sha=new_sha,
        repo=repo, write_set=["src"],
    )
    assert plan["paths"] == ["docs/new.md", "docs/removed.md", "docs/trusted.md"]
    synced = apply_upstream_sync(
        run_dir=run_dir, code="T-01", repo=repo,
        new_integration_sha=new_sha, plan=plan,
    )
    assert synced == ["docs/new.md", "docs/removed.md", "docs/trusted.md"]
    snapshot = run_dir / "task_baselines" / "T-01" / "snapshot"
    assert (snapshot / "docs/trusted.md").read_text(encoding="utf-8") == "v2\n"
    assert not (snapshot / "docs/removed.md").exists()
    assert (snapshot / "docs/new.md").read_text(encoding="utf-8") == "new\n"
    assert (snapshot / "docs/worker_deleted.md").read_text(encoding="utf-8") == "v1\n"
    assert (snapshot / "docs/worker_edited.md").read_text(encoding="utf-8") == "v1\n"
    assert (snapshot / "src/owned.py").read_text(encoding="utf-8") == "v1\n"
    # Local deletion and local edits remain untouched in the worktree.
    assert not (wt / "docs/worker_deleted.md").exists()
    assert (wt / "docs/worker_edited.md").read_text(encoding="utf-8") == "worker\n"
    assert (wt / "src/owned.py").read_text(encoding="utf-8") == "worker-owned\n"
    manifest = verify_task_baseline(
        run_dir=run_dir, run_id="run-1", code="T-01",
        approved_baseline_hashes={"PLAN": "h" * 64}, write_set=["src"],
        integration_sha=new_sha,
    )
    assert manifest["integration_sha"] == new_sha
    assert manifest["upstream_syncs"][-1]["paths"] == plan["paths"]
    assert not any(path_in_scope(path, "src") for path in plan["paths"])


async def test_missing_baseline_prevents_merge(tmp_path, monkeypatch):
    env = await _env(tmp_path, monkeypatch)
    try:
        env.run.limits["orchestrator"]["max_repair_rounds"] = 1
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/a.py", "content": "VALUE = 1\n",
            }}]},
            {"done": True, "summary": "done", "files": ["src/a.py"]},
            {"verdict": "fail", "issues": [{"text": "blocked once", "blocking": True, "kind": "缺陷"}]},
        ]
        await env.bench.execute_task(env.run, "T-01")
        task = env.run.tasks["T-01"]
        wt = Path(task["attempt"]["worktree"])
        manifest = Path(task["attempt"]["baseline_manifest"])
        snapshot = Path(task["attempt"]["diff_baseline"])
        manifest.unlink()
        import shutil

        shutil.rmtree(snapshot)
        integration_before = head_sha(env.repo)
        review_before = env.provider.review_calls
        (wt / "src/a.py").write_text("VALUE = 2\n", encoding="utf-8")

        result = await env.bench._accept_review_merge(env.run, "T-01", wt, None)

        assert result["state"] != "done"
        assert result["kind"] == "基线需人工核对"
        assert "missing_baseline" in result["reason"]
        assert task.get("needs_reconciliation") is True
        assert head_sha(env.repo) == integration_before
        assert env.provider.review_calls == review_before
    finally:
        await _close(env)


async def test_clean_repair_reuses_work_and_cancellation_is_scoped(tmp_path, monkeypatch):
    env = await _env(tmp_path, monkeypatch, write_set=["src"])
    try:
        (env.repo / "src").mkdir(parents=True, exist_ok=True)
        (env.repo / "src" / "base.py").write_text("BASE = 1\n", encoding="utf-8")
        commit(env.repo, "seed source")
        env.provider.queue = [
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/a.py", "content": "A = 1\n",
            }}]},
            {"done": True, "summary": "first implementation", "files": ["src/a.py"]},
            {"verdict": "fail", "issues": [{"text": "补充行为", "blocking": True, "kind": "缺陷"}]},
            {"tool_calls": [{"name": "write_file", "arguments": {
                "path": "src/b.py", "content": "B = 2\n",
            }}]},
            {"done": True, "summary": "repair keeps earlier work", "files": ["src/a.py", "src/b.py"]},
            {"verdict": "pass", "issues": []},
        ]

        result = await env.bench.execute_task(env.run, "T-01")

        assert result["state"] == "done"
        task = env.run.tasks["T-01"]
        wt = Path(task["attempt"]["worktree"])
        manifest_path = Path(task["attempt"]["baseline_manifest"])
        snapshot = Path(task["attempt"]["diff_baseline"])
        created_before = json.loads(manifest_path.read_text(encoding="utf-8"))["created_at"]
        assert (wt / "src/a.py").read_text(encoding="utf-8") == "A = 1\n"
        assert (wt / "src/b.py").read_text(encoding="utf-8") == "B = 2\n"
        assert (env.repo / "src/a.py").read_text(encoding="utf-8") == "A = 1\n"
        assert (env.repo / "src/b.py").read_text(encoding="utf-8") == "B = 2\n"
        assert len(task.get("attempt_history") or []) >= 1
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest["created_at"] == created_before
        assert len(manifest["repair_chain"]) >= 2
        assert snapshot.is_dir()

        root = manifest_path.parent
        temp = root / f"snapshot-tmp-{task['attempt']['attempt_id']}"
        temp.mkdir()
        (temp / "junk").write_text("tmp", encoding="utf-8")
        audit = root / "audit.txt"
        audit.write_text("keep audit evidence", encoding="utf-8")
        removed = cleanup_attempt_temp(
            run_dir=env.bench.run_directory(env.run), code="T-01",
            attempt_id=task["attempt"]["attempt_id"],
        )
        assert removed == [temp.name]
        assert not temp.exists()
        assert snapshot.is_dir() and manifest_path.is_file()
        assert wt.is_dir() and audit.read_text(encoding="utf-8") == "keep audit evidence"
    finally:
        await _close(env)
