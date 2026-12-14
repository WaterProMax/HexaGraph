from __future__ import annotations

import asyncio
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.tools import sandbox
from app.workspace import atomic


def test_concurrent_atomic_records_are_complete_and_temporary_files_are_private(tmp_path):
    target = tmp_path / "SPEC.json"

    def write(index):
        atomic.write_text_atomic(target, json.dumps({"index": index, "text": "data" * 2000}))

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write, range(60)))
    assert json.loads(target.read_text())["index"] in range(60)
    assert not list(tmp_path.glob("*.tmp"))


def test_atomic_replace_retries_transient_lock_and_preserves_old_record_on_permanent_failure(tmp_path, monkeypatch):
    target = tmp_path / "SPEC.json"
    target.write_text("old", encoding="utf-8")
    replace = atomic.os.replace
    calls = []

    def transient(source, destination):
        calls.append(source)
        if len(calls) < 3:
            raise PermissionError("file is temporarily shared")
        replace(source, destination)

    monkeypatch.setattr(atomic.os, "replace", transient)
    monkeypatch.setattr(atomic.time, "sleep", lambda _: None)
    atomic.write_text_atomic(target, "new")
    assert target.read_text() == "new"
    assert len(calls) == 3

    def denied(*args):
        raise PermissionError("permanent")

    monkeypatch.setattr(atomic.os, "replace", denied)
    with pytest.raises(PermissionError, match="permanent"):
        atomic.write_text_atomic(target, "must not replace")
    assert target.read_text() == "new"
    assert not list(tmp_path.glob("*.tmp"))


async def test_missing_allowed_command_returns_actionable_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "command_executable", lambda _, **_kwargs: None)
    result = await sandbox.run_command(
        ["grep", "-q", "x", "file"], cwd=tmp_path, whitelist=["grep"], timeout=3, env_allow=["PATH"]
    )
    assert result["exit_code"] == 127
    assert result["error_category"] == "command_unavailable"
    assert result["cmd"] == ["grep", "-q", "x", "file"]


async def test_service_venv_command_is_resolved_from_child_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "")
    result = await sandbox.run_command(
        ["pytest", "--version"], cwd=tmp_path, whitelist=["pytest"], timeout=15,
        env_allow=["PATH", "SYSTEMROOT", "WINDIR"],
    )
    assert result["exit_code"] == 0, result
    assert "pytest" in result["output"]


@pytest.mark.skipif(os.name != "nt", reason="Windows process ownership")
async def test_short_command_cannot_exit_before_job_ownership(tmp_path, monkeypatch):
    create = asyncio.create_subprocess_exec

    async def delayed(*args, **kwargs):
        process = await create(*args, **kwargs)
        # Reproduces a loaded server between process creation and Job attachment.
        time.sleep(.2)
        return process

    monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", delayed)
    for code in (0, 7):
        (tmp_path / "short.py").write_text(f"raise SystemExit({code})\n", encoding="utf-8")
        result = await sandbox.run_command(
            ["python", "short.py"], cwd=tmp_path, whitelist=["python"], timeout=10,
            env_allow=["PATH", "SYSTEMROOT", "WINDIR"],
        )
        assert result["exit_code"] == code, result


@pytest.mark.skipif(os.name != "nt", reason="Git for Windows installation")
async def test_installed_git_grep_keeps_approved_command_semantics(tmp_path):
    if not sandbox.command_executable("grep"):
        pytest.skip("Git installation does not include grep")
    (tmp_path / "app.json").write_text('{"pages":["pages/index/index"]}', encoding="utf-8")
    for pattern, expected in (("pages/index/index", 0), ("does-not-exist", 1)):
        result = await sandbox.run_command(
            ["grep", "-q", pattern, "app.json"], cwd=tmp_path, whitelist=["grep"], timeout=10,
            env_allow=["PATH", "SYSTEMROOT", "WINDIR"],
        )
        assert result["exit_code"] == expected, result
