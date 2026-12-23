"""Phase 6A.1: an installer timeout/cancel must not leave residual processes
or cache locks that block an immediate retry."""
from __future__ import annotations

import asyncio
import fcntl
import os
import sys
from pathlib import Path

import psutil
import pytest

from app.workspace.local_run import LocalRunError, LocalRunManager, Session


HOLDER = r'''
import fcntl, os, subprocess, sys, time
lock_path, pid_path = sys.argv[1], sys.argv[2]
child = subprocess.Popen([sys.executable, "-c", """
import fcntl, os, sys, time
with open(sys.argv[1], "w") as handle:
    fcntl.flock(handle, fcntl.LOCK_EX)
    handle.write(str(os.getpid()))
    handle.flush()
    time.sleep(60)
""", lock_path])
with open(pid_path, "w") as handle:
    handle.write(f"{os.getpid()} {child.pid}")
time.sleep(60)
'''


def _write_holder(tmp_path: Path) -> tuple[Path, Path, Path]:
    script = tmp_path / "holder.py"
    script.write_text(HOLDER, encoding="utf-8")
    lock = tmp_path / "install.lock"
    pids = tmp_path / "pids.txt"
    return script, lock, pids


async def _wait_for_file(path: Path, timeout: float = 5.0) -> str:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if path.exists() and path.read_text(encoding="utf-8").strip():
            return path.read_text(encoding="utf-8").strip()
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out waiting for {path.name}")


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).is_running() and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def _lock_is_free(lock: Path) -> bool:
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        finally:
            pass
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    finally:
        os.close(fd)


async def test_timeout_cleanup_kills_install_tree_before_immediate_retry(tmp_path):
    manager = LocalRunManager()
    manager.install_timeout_s = 0.35
    session = Session(tmp_path / "session")
    session.root.mkdir(parents=True)
    control_session = Session(tmp_path / "control")
    control_session.root.mkdir(parents=True)
    script, lock, pids = _write_holder(tmp_path)
    control = await manager._spawn(
        control_session,
        [sys.executable, "-c", "import time; time.sleep(60)"],
        tmp_path, dict(os.environ), "control",
    )
    try:
        with pytest.raises(LocalRunError, match="超时"):
            await manager._install(
                session, [sys.executable, str(script), str(lock), str(pids)],
                tmp_path, dict(os.environ), "environment",
            )
        parent_pid, child_pid = map(int, pids.read_text(encoding="utf-8").split())
        assert not _alive(parent_pid), "timed-out installer parent must be terminated before retry"
        assert not _alive(child_pid), "timed-out installer child must not keep cache lock alive"
        assert _lock_is_free(lock), "cache lock must be released before a retry starts"
        assert session.processes == [] and session.identities == {}
        assert not [task for task in session.readers if not task.done()]
        # Immediate retry in the same session succeeds without waiting for a stale child.
        await asyncio.wait_for(
            manager._install(
                session, [sys.executable, "-c", "print('retry-ok')"],
                tmp_path, dict(os.environ), "environment",
            ),
            timeout=5,
        )
        assert any("retry-ok" in entry["text"] for entry in session.logs)
        assert control.returncode is None and _alive(control.pid), "unrelated control process was killed"
    finally:
        await manager._cleanup(session)
        await manager._cleanup(control_session)


async def test_cancel_during_install_terminates_owned_process_and_keeps_other_process(tmp_path):
    manager = LocalRunManager()
    manager.install_timeout_s = 30
    session = Session(tmp_path / "session")
    session.root.mkdir(parents=True)
    control_session = Session(tmp_path / "control")
    control_session.root.mkdir(parents=True)
    script, lock, pids = _write_holder(tmp_path)
    control = await manager._spawn(
        control_session,
        [sys.executable, "-c", "import time; time.sleep(60)"],
        tmp_path, dict(os.environ), "control",
    )
    try:
        task = asyncio.create_task(manager._install(
            session, [sys.executable, str(script), str(lock), str(pids)],
            tmp_path, dict(os.environ), "environment",
        ))
        await _wait_for_file(pids)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        parent_pid, child_pid = map(int, pids.read_text(encoding="utf-8").split())
        assert not _alive(parent_pid) and not _alive(child_pid)
        assert _lock_is_free(lock)
        assert session.processes == [] and session.identities == {}
        assert control.returncode is None and _alive(control.pid)
    finally:
        await manager._cleanup(session)
        await manager._cleanup(control_session)


async def test_normal_install_reaps_bookkeeping_and_cleanup_is_idempotent(tmp_path):
    manager = LocalRunManager()
    manager.install_timeout_s = 5
    session = Session(tmp_path / "session")
    session.root.mkdir(parents=True)
    try:
        await manager._install(
            session, [sys.executable, "-c", "print('done')"],
            tmp_path, dict(os.environ), "environment",
        )
        assert session.processes == [] and session.identities == {}
        assert not [task for task in session.readers if not task.done()]
        await manager._cleanup(session)
        await manager._cleanup(session)
    finally:
        await manager._cleanup(session)


async def test_install_failure_reaps_bookkeeping(tmp_path):
    manager = LocalRunManager()
    manager.install_timeout_s = 5
    session = Session(tmp_path / "session")
    session.root.mkdir(parents=True)
    try:
        with pytest.raises(LocalRunError, match="失败"):
            await manager._install(
                session, [sys.executable, "-c", "import sys; sys.exit(2)"],
                tmp_path, dict(os.environ), "environment",
            )
        assert session.processes == [] and session.identities == {}
        assert not [task for task in session.readers if not task.done()]
    finally:
        await manager._cleanup(session)


async def test_project_cache_is_shared_across_workspaces_and_symlink_escape_blocked(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from app.workspace.execution_environment import ExecutionEnvironment

    project = tmp_path / "project"
    (project / ".hexagraph").mkdir(parents=True)
    root1 = project / "runs" / "r1" / "repo"
    root2 = project / "runs" / "r2" / "wt" / "T01"
    root1.mkdir(parents=True)
    root2.mkdir(parents=True)
    task = {"card": {"code": "T01", "write_set": [], "outputs": [], "acceptance": []}}
    run1 = SimpleNamespace(id="r1", project_id="p", tasks={"T01": task}, artifacts={})
    run2 = SimpleNamespace(id="r2", project_id="p", tasks={"T01": task}, artifacts={})
    bench = SimpleNamespace(
        projects={"p": {"directory": str(project)}},
        run_directory=lambda this_run: project / "runs" / this_run.id,
        automation=SimpleNamespace(check=Mock(), _wait_unpaused=AsyncMock()),
        budget=lambda _: {"limit": 0, "used": 0}, _automation_environment_cache={},
        emit=Mock(), local_runner=SimpleNamespace(_install=AsyncMock(), _cleanup=AsyncMock()),
    )
    env1 = ExecutionEnvironment(bench, run1, root1)
    env2 = ExecutionEnvironment(bench, run2, root2)
    assert env1.env["UV_CACHE_DIR"] == env2.env["UV_CACHE_DIR"]
    assert env1.env["PIP_CACHE_DIR"] == env2.env["PIP_CACHE_DIR"]
    assert Path(env1.env["UV_CACHE_DIR"]).resolve().is_relative_to(project.resolve())
    # A cache symlink escaping the project is rejected before install/verify.
    outside = tmp_path / "outside-cache"
    outside.mkdir()
    cache = project / ".hexagraph" / "uv-cache"
    if cache.exists() or cache.is_symlink():
        if cache.is_symlink():
            cache.unlink()
    cache.symlink_to(outside, target_is_directory=True)
    with pytest.raises(LocalRunError, match="缓存|链接"):
        ExecutionEnvironment(bench, run1, root1)


async def test_timeout_error_and_attempt_cap_are_bounded_without_manifest_rewrite(tmp_path):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from app.tools.environment import EnvironmentToolset
    from app.workspace.local_run import LocalRunError

    directory = tmp_path / "project"
    run_root = directory / "runs" / "current"
    root = run_root / "repo"
    root.mkdir(parents=True)
    (root / "environment").mkdir()
    manifest = root / "environment" / "requirements-dev.txt"
    manifest.write_text("pytest==9.2.0\nruff==0.17.3\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_smoke.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")
    task = {"card": {"code": "T01", "write_set": ["environment/requirements-dev.txt"], "outputs": [], "acceptance": [{"cmd": ["python", "-m", "pytest", "-q", "tests/test_smoke.py"]}]}}
    run = SimpleNamespace(id="current", project_id="project", tasks={"T01": task}, artifacts={})
    local_runner = SimpleNamespace(_install=AsyncMock(side_effect=LocalRunError("environment 依赖安装超时（阶段=environment，时限=240s）")), _cleanup=AsyncMock())
    bench = SimpleNamespace(
        projects={"project": {"directory": str(directory)}},
        run_directory=lambda _: run_root,
        automation=SimpleNamespace(check=Mock(), _wait_unpaused=AsyncMock()),
        budget=lambda _: {"limit": 1000, "used": 0}, _automation_environment_cache={},
        emit=Mock(), local_runner=local_runner,
    )
    from app.workspace.execution_environment import ExecutionEnvironment
    env = ExecutionEnvironment(bench, run, root)
    tools = EnvironmentToolset(env)
    hints = env.target_evidence()
    config = {"configuration": {"languages": [], "summary": "python tests", "targets": [{key: hint[key] for key in ("runtime", "cwd", "purpose")} for hint in hints]}}
    # One tool call performs one install attempt and returns the diagnosed stage/time;
    # it never silently auto-retries or rewrites the manifest.
    result = await tools.execute("prepare_environment", config)
    assert result["ok"] is False and "阶段=environment" in result["error"] and "时限=240s" in result["error"]
    assert local_runner._install.await_count == 1
    assert env.attempts == 1
    assert manifest.read_text(encoding="utf-8") == "pytest==9.2.0\nruff==0.17.3\n"
    # Existing remaining-attempt limit is preserved.
    env.attempts = 3
    result = await tools.execute("prepare_environment", config)
    assert result["ok"] is False and "三次" in result["error"]
    assert local_runner._install.await_count == 1


async def test_blocked_preparing_run_is_recoverable_without_duplicate_tasks(tmp_path):
    from app.execution.baseline import hash_artifact
    from tests.e2e.test_project_automation import body, setup

    bench, run, _project, gate, _provider = await setup(tmp_path / "blocked")
    try:
        await bench.resolve_gate(
            run, gate["id"], "approve", {"reason": "approved plan"}, actor="owner",
            expected_revision=run.revision,
        )
        run.artifacts["automation"] = {
            "status": "blocked", "plan_hash": hash_artifact(run.artifacts["plan"]),
            "gate_id": gate["id"], "execution": "trusted_local",
            "error": "环境规划 Agent 未完成真实环境验证：环境依赖安装超时",
            "services": [], "error_type": "LocalRunError", "phase": "preparing_environment",
            "task_code": "",
        }
        before_ids = set(run.tasks)
        before_attempts = {code: list(t.get("attempt_history") or []) for code, t in run.tasks.items()}
        before_evidence = {code: list(t.get("evidence") or []) for code, t in run.tasks.items()}

        async def idle_drive(_run):
            await asyncio.sleep(0)

        bench.automation._drive = idle_drive
        state = await bench.automation.start(
            run, gate_id=gate["id"], plan_hash=hash_artifact(run.artifacts["plan"]),
            expected_revision=run.revision,
        )
        assert state["status"] == "preparing"
        assert state.get("error", "") == ""
        assert set(run.tasks) == before_ids
        assert {code: list(t.get("attempt_history") or []) for code, t in run.tasks.items()} == before_attempts
        assert {code: list(t.get("evidence") or []) for code, t in run.tasks.items()} == before_evidence
        assert all(t.get("tokens_used", 0) == 0 for t in run.tasks.values())
        task = bench.automation.tasks[run.id]
        await asyncio.sleep(0.02)
        if not task.done():
            await bench.automation.stop(run)
    finally:
        await bench.close()
