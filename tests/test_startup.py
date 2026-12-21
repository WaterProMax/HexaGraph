"""T-06 启动脚本与稳定性校验测试（F6 / NF1 / M4）。

覆盖：
- 指定数据目录的启动入口可重复执行；
- 健康检查通过后才允许交互；
- 数据目录不可写时启动失败（非零退出码，且不进入交互）。
"""

from __future__ import annotations

import io
import os
import stat
import sys
from pathlib import Path

import pytest

from src.app import AppConfig
from src.run import (
    EXIT_OK,
    EXIT_STARTUP_FAILED,
    main,
    run_interactive,
    startup,
)


def _run_main(argv, stdin_text: str = ""):
    """以注入的 stdin/stdout/stderr 调用 main，返回 (code, out, err)。"""
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, stdin=io.StringIO(stdin_text), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


# --- 启动入口 ------------------------------------------------------------
def test_startup_ok_with_data_dir(tmp_path):
    data_dir = tmp_path / "data"
    result = startup(["--data-dir", str(data_dir)])
    assert result.ok is True
    assert result.exit_code == EXIT_OK
    assert result.health["healthy"] is True
    assert result.health["status"] == "ok"
    assert result.data_dir == data_dir
    assert result.app is not None
    assert result.app.store.data_dir == data_dir


def test_startup_creates_data_dir(tmp_path):
    data_dir = tmp_path / "nested" / "data"
    result = startup(["--data-dir", str(data_dir)])
    assert result.ok is True
    assert data_dir.is_dir()


def test_startup_is_repeatable(tmp_path):
    """同一数据目录重复启动都应成功，且数据保留。"""
    data_dir = tmp_path / "data"
    first = startup(["--data-dir", str(data_dir)])
    assert first.ok is True
    _, payload = first.app.api.add_todo({"title": "买牛奶"})
    todo_id = payload["todo"]["id"]

    second = startup(["--data-dir", str(data_dir)])
    assert second.ok is True
    status, listed = second.app.api.list_todos()
    assert status == 200
    assert [t["id"] for t in listed["todos"]] == [todo_id]


def test_startup_with_config_object(tmp_path):
    result = startup(config=AppConfig(tmp_path / "data"))
    assert result.ok is True


# --- 健康检查通过后才允许交互 -------------------------------------------
def test_main_enters_interactive_after_health_ok(tmp_path):
    data_dir = tmp_path / "data"
    code, out, err = _run_main(
        ["--data-dir", str(data_dir)], stdin_text="add 买牛奶\nlist\nquit\n"
    )
    assert code == EXIT_OK
    assert err == ""
    assert "买牛奶" in out
    assert (data_dir / "todos.json").exists()


def test_run_interactive_handles_commands(tmp_path):
    result = startup(["--data-dir", str(tmp_path / "data")])
    assert result.ok is True
    out = io.StringIO()
    code = run_interactive(
        result.app,
        stdin=io.StringIO("add 写周报\nlist\nquit\n"),
        stdout=out,
    )
    assert code == EXIT_OK
    assert "写周报" in out.getvalue()


def test_run_interactive_unknown_command_is_reported(tmp_path):
    result = startup(["--data-dir", str(tmp_path / "data")])
    out = io.StringIO()
    run_interactive(result.app, stdin=io.StringIO("bogus\nquit\n"), stdout=out)
    assert "未知命令" in out.getvalue()


# --- 数据目录不可写时启动失败 -------------------------------------------
def _make_unwritable(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(stat.S_IRUSR | stat.S_IXUSR)


def test_startup_fails_when_data_dir_unwritable(tmp_path):
    data_dir = tmp_path / "readonly"
    _make_unwritable(data_dir)
    try:
        if os.access(data_dir, os.W_OK):
            pytest.skip("当前用户可绕过目录权限（如 root），无法构造不可写场景")
        result = startup(["--data-dir", str(data_dir)])
        assert result.ok is False
        assert result.exit_code == EXIT_STARTUP_FAILED
        assert result.health["healthy"] is False
        assert result.health["status"] == "error"
        assert result.health["writable"] is False
    finally:
        data_dir.chmod(stat.S_IRWXU)


def test_main_fails_and_skips_interaction_when_unwritable(tmp_path):
    data_dir = tmp_path / "readonly"
    _make_unwritable(data_dir)
    try:
        if os.access(data_dir, os.W_OK):
            pytest.skip("当前用户可绕过目录权限（如 root），无法构造不可写场景")
        code, out, err = _run_main(
            ["--data-dir", str(data_dir)], stdin_text="add 买牛奶\n"
        )
        assert code == EXIT_STARTUP_FAILED
        assert "启动失败" in err
        # 未进入交互：没有执行任何命令输出
        assert "买牛奶" not in out
        assert not (data_dir / "todos.json").exists()
    finally:
        data_dir.chmod(stat.S_IRWXU)


def test_startup_fails_when_data_file_corrupted(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "todos.json").write_text("{not json", encoding="utf-8")
    result = startup(["--data-dir", str(data_dir)])
    assert result.ok is False
    assert result.exit_code == EXIT_STARTUP_FAILED
    assert result.health["status"] == "error"


def test_main_fails_on_corrupted_data_file(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "todos.json").write_text("{not json", encoding="utf-8")
    code, out, err = _run_main(["--data-dir", str(data_dir)], stdin_text="list\n")
    assert code == EXIT_STARTUP_FAILED
    assert "启动失败" in err
    assert out == ""


def test_startup_fails_when_data_dir_is_a_file(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    result = startup(["--data-dir", str(blocker)])
    assert result.ok is False
    assert result.exit_code == EXIT_STARTUP_FAILED


# --- 模块可直接执行 ------------------------------------------------------
def test_module_entrypoint_returns_int(tmp_path):
    """``python -m src.run`` 的入口函数返回整数退出码。"""
    import src.run as run_module

    assert callable(run_module.main)
    code = run_module.main(
        ["--data-dir", str(tmp_path / "data")],
        stdin=io.StringIO("quit\n"),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert code == EXIT_OK
    assert sys.modules["src.run"] is run_module
