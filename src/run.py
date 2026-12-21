"""M4 本地启动入口（契约 F6 / NF1）。

职责：
1. 通过 ``--data-dir`` 指定数据目录，提供可重复的本地启动入口；
2. 启动时先执行健康检查（契约 C7），只有健康检查通过才进入交互循环；
3. 数据目录不可写（或数据文件损坏）时启动失败，返回非零退出码，不进入交互。

设计要点：
- ``startup`` 只做「解析参数 -> 装配应用 -> 健康检查 -> 决定是否可交互」，
  不阻塞、不读标准输入，便于测试与脚本复用；
- ``run_interactive`` 在健康检查通过后才读取标准输入，逐行处理命令；
- ``main`` 是命令行入口，返回进程退出码：0 表示正常结束，1 表示启动失败。

交互命令（每行一条，参数以空白分隔）：
- ``list [all|undone|done]``  列出待办
- ``add <标题>``              新增待办
- ``done <id>``               标记完成
- ``undone <id>``             标记未完成
- ``rename <id> <标题>``      修改标题
- ``delete <id>``             删除待办
- ``health``                  重新执行健康检查
- ``help``                    显示帮助
- ``quit`` / ``exit``         退出
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from src.app import App, AppConfig, create_app, parse_args
from src.health import check_health

__all__ = [
    "EXIT_OK",
    "EXIT_STARTUP_FAILED",
    "StartupResult",
    "main",
    "run_interactive",
    "startup",
]

EXIT_OK = 0
EXIT_STARTUP_FAILED = 1

HELP_TEXT = """可用命令：
  list [all|undone|done]   列出待办
  add <标题>               新增待办
  done <id>                标记完成
  undone <id>              标记未完成
  rename <id> <标题>       修改标题
  delete <id>              删除待办
  health                   重新执行健康检查
  help                     显示本帮助
  quit / exit              退出
"""


@dataclass
class StartupResult:
    """启动结果：健康检查是否通过，以及装配好的应用（失败时为 ``None``）。"""

    ok: bool
    app: App | None
    health: dict[str, Any]
    data_dir: Path

    @property
    def exit_code(self) -> int:
        return EXIT_OK if self.ok else EXIT_STARTUP_FAILED


def startup(
    argv: Sequence[str] | None = None,
    *,
    config: AppConfig | None = None,
) -> StartupResult:
    """解析参数、装配应用并执行健康检查。

    健康检查未通过时 ``ok`` 为 ``False``，调用方不得进入交互。
    """
    if config is None:
        config = parse_args(argv)
    app = create_app(config)
    health = check_health(app.store)
    ok = bool(health.get("healthy")) and health.get("status") == "ok"
    return StartupResult(ok=ok, app=app, health=health, data_dir=config.data_dir)


def _format_todo(todo: dict[str, Any]) -> str:
    mark = "x" if todo.get("done") else " "
    return f"[{mark}] {todo.get('id', '')}  {todo.get('title', '')}"


def _handle_command(app: App, line: str, out: TextIO) -> bool:
    """处理一行交互命令；返回 ``False`` 表示应退出交互。"""
    parts = line.strip().split(maxsplit=1)
    if not parts:
        return True
    command = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else ""

    if command in {"quit", "exit"}:
        return False
    if command == "help":
        out.write(HELP_TEXT)
        return True
    if command == "health":
        result = check_health(app.store)
        out.write(f"healthy={result['healthy']} status={result['status']}\n")
        return True
    if command == "list":
        status, payload = app.api.list_todos(rest.strip() or None)
        if status != 200:
            out.write(f"错误: {payload.get('error', status)}\n")
            return True
        out.writelines(_format_todo(todo) + "\n" for todo in payload["todos"])
        counts = payload["counts"]
        out.write(
            f"共 {counts['all']} 条，未完成 {counts['undone']}，已完成 {counts['done']}\n"
        )
        return True
    if command == "add":
        status, payload = app.api.add_todo({"title": rest})
        if status != 201:
            out.write(f"错误: {payload.get('error', status)}\n")
            return True
        out.write("已新增: " + _format_todo(payload["todo"]) + "\n")
        return True
    if command in {"done", "undone"}:
        status, payload = app.api.set_done(rest.strip(), {"done": command == "done"})
        if status != 200:
            out.write(f"错误: {payload.get('error', status)}\n")
            return True
        out.write("已更新: " + _format_todo(payload["todo"]) + "\n")
        return True
    if command == "rename":
        todo_id, _, title = rest.partition(" ")
        status, payload = app.api.update_title(todo_id.strip(), {"title": title})
        if status != 200:
            out.write(f"错误: {payload.get('error', status)}\n")
            return True
        out.write("已更新: " + _format_todo(payload["todo"]) + "\n")
        return True
    if command == "delete":
        status, payload = app.api.delete_todo(rest.strip())
        if status != 200:
            out.write(f"错误: {payload.get('error', status)}\n")
            return True
        out.write("已删除\n")
        return True

    out.write(f"未知命令: {command}（输入 help 查看帮助）\n")
    return True


def run_interactive(
    app: App,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """在健康检查通过后进入交互循环，返回退出码。"""
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stdout.write(f"数据目录: {app.store.data_dir}\n")
    stdout.write(HELP_TEXT)
    for line in stdin:
        if not _handle_command(app, line, stdout):
            break
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """命令行入口：健康检查通过才进入交互；否则启动失败返回非零退出码。"""
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr

    result = startup(argv)
    if not result.ok:
        detail = result.health.get("detail") or "健康检查未通过"
        stderr.write(f"启动失败：数据目录不可用（{result.data_dir}）：{detail}\n")
        return EXIT_STARTUP_FAILED

    assert result.app is not None
    return run_interactive(result.app, stdin=stdin, stdout=stdout)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
