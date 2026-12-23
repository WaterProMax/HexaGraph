from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
from pathlib import Path
from typing import Any

from app.errors import CommandDenied, WriteDenied


def normalize_under(root: Path, raw: str) -> Path:
    if raw.startswith("~"):
        raise WriteDenied("拒绝 home 路径")
    candidate = Path(raw)
    if candidate.is_absolute():
        raise WriteDenied("拒绝绝对路径")
    root = root.resolve()
    target = (root / raw).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise WriteDenied(f"路径越界: {raw}") from exc
    if target.is_symlink():
        real = target.resolve()
        try:
            real.relative_to(root)
        except ValueError as exc:
            raise WriteDenied(f"符号链接逃逸: {raw}") from exc
    return target


def in_write_set(path: Path, root: Path, write_set: list[str]) -> bool:
    rel = path.relative_to(root.resolve()).as_posix()
    for item in write_set:
        prefix = item.strip().lstrip("./")
        if rel == prefix or rel.startswith(prefix.rstrip("/") + "/") or prefix == ".":
            return True
    return False


_SHELL_META = set(";&|`$<>")

def split_simple_command(cmd: list[str]) -> list[str]:
    """把模型常写的单元素命令串（如 ``"npm run build --workspace server"``）
    拆回 argv 数组。只拆不含 shell 元字符的元素：含 ``|``/``>``/``;``/``&``
    等的一律保持原样，随后会被 command_allowed 拒绝——不提供任何 shell 语义。
    """
    import shlex

    if len(cmd) != 1:
        return list(cmd)
    out: list[str] = []
    for arg in cmd:
        if isinstance(arg, str) and any(ch.isspace() for ch in arg) and not any(ch in arg for ch in _SHELL_META):
            try:
                out.extend(shlex.split(arg))
                continue
            except ValueError:
                pass
        out.append(arg)
    return out


def command_allowed(cmd: list[str], whitelist: list[str], forbidden: list[str] | None = None) -> bool:
    if not cmd:
        return False
    if any(any(ch in arg for ch in _SHELL_META) for arg in cmd):
        return False
    for prefix in forbidden or []:
        parts = prefix.split()
        if not parts:
            continue
        if cmd[: len(parts)] == parts:
            return False
        if len(cmd) >= 3 and cmd[0] in {"python", "python3"} and cmd[1] == "-m" and cmd[2] == parts[0]:
            return False
    for prefix in whitelist:
        parts = prefix.split()
        if cmd[: len(parts)] == parts:
            return True
    return False


def _resolve_node_cli(cmd: list[str]) -> list[str]:
    """Windows 上 npm/npx 是 .cmd 包装脚本，CreateProcess 无法直接执行
    （WinError 2）。解析成 ``node npm-cli.js ...``，不经任何 shell。
    """
    if os.name != "nt" or not cmd or cmd[0] not in {"npm", "npx"}:
        return cmd
    node = shutil.which("node")
    if not node:
        return cmd
    root = Path(node).resolve().parent
    script = "npm-cli.js" if cmd[0] == "npm" else "npx-cli.js"
    cli = root / "node_modules" / "npm" / "bin" / script
    if cli.is_file():
        return [str(node), str(cli), *cmd[1:]]
    return cmd


def _project_environment(cwd: Path) -> Path | None:
    # Worktrees and acceptance commands live below their project's root.
    # Legacy/test workspaces without a managed environment keep the old behavior.
    for root in (cwd.resolve(), *cwd.resolve().parents):
        if (root / ".git").exists() and (root / ".hexagraph/project.json").is_file():
            environment = root / ".venv"
            if (environment / "pyvenv.cfg").is_file():
                return environment
    return None


def command_executable(name: str, *, path: str | None = None) -> str | None:
    """Resolve installed tools without adding shell behavior or changing argv."""
    found = shutil.which(name, path=path)
    if found:
        return found
    if os.name == "nt" and name in {"grep", "test"}:
        git = shutil.which("git")
        if git:
            candidate = Path(git).resolve().parent.parent / "usr" / "bin" / f"{name}.exe"
            if candidate.is_file():
                return str(candidate)
    return None


async def run_command(
    cmd: list[str],
    *,
    cwd: Path,
    whitelist: list[str],
    timeout: int,
    env_allow: list[str],
    truncate: int = 8000,
    forbidden: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    cmd = split_simple_command(cmd)
    if not command_allowed(cmd, whitelist, forbidden):
        raise CommandDenied(f"命令不在白名单: {cmd}")
    cmd = _resolve_node_cli(cmd)
    env = {k: os.environ[k] for k in env_allow if k in os.environ}
    if extra_env:
        env.update({str(key): str(value) for key, value in extra_env.items()})
    if os.name == "nt":
        # Windows/Python require these OS paths even for a minimal allowlist.
        for name in ("SYSTEMROOT", "WINDIR"):
            if name in os.environ:
                env[name] = os.environ[name]
    # 优先使用项目自己的 venv；旧工作区才回退到服务环境，避免命中系统 Python。
    environment = _project_environment(cwd) or Path(sys.prefix)
    if "PATH" in env:
        venv_bin = environment / ("Scripts" if os.name == "nt" else "bin")
        if venv_bin.is_dir():
            env["PATH"] = str(venv_bin) + os.pathsep + env["PATH"]
    if environment != Path(sys.prefix):
        env.pop("PYTHONPATH", None)
        env["VIRTUAL_ENV"] = str(environment)
    # Windows 的 CreateProcess 对裸可执行名会先搜父进程所在目录（uv 基础解释器目录），
    # 再搜子进程 PATH；因此 python 必须显式解析成 venv 的绝对路径。
    resolved = list(cmd)
    if resolved and resolved[0] in {"python", "python3", "py"}:
        venv_python = environment / ("Scripts" if os.name == "nt" else "bin") / (
            "python.exe" if os.name == "nt" else "python"
        )
        if venv_python.is_file():
            resolved[0] = str(venv_python)
    elif resolved and resolved[0] in {"pytest", "ruff"} and environment != Path(sys.prefix):
        resolved = [str(environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")), "-m", *resolved]
    if resolved:
        executable = command_executable(resolved[0], path=env.get("PATH"))
        if not executable:
            return {
                "exit_code": 127, "output": f"当前主机找不到命令：{resolved[0]}；请修订任务命令或准备工具。",
                "error_category": "command_unavailable", "cmd": list(cmd), "cwd": str(cwd),
                "timeout": False, "truncated": False,
            }
        resolved[0] = executable
    launch_input = None
    if os.name == "nt":
        resolved = [sys.executable, "-I", str(Path(__file__).with_name("_windows_command.py")), json.dumps(resolved)]
        launch_input = b"run\n"
    # 不把 __pycache__ 写进工作树：并发 merge 时 dirty 工作区会被误判成合并冲突。
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    proc = await asyncio.create_subprocess_exec(
        *resolved,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.PIPE if launch_input is not None else None,
        start_new_session=True,
    )
    job = None

    async def terminate() -> None:
        if job is not None:
            await asyncio.to_thread(job.close)
        elif os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif proc.returncode is None:
            proc.kill()
        await proc.wait()

    try:
        if os.name == "nt":
            from app.tools.process_job import WindowsJob

            job = WindowsJob(proc.pid)
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(input=launch_input), timeout=timeout)
        except TimeoutError:
            await terminate()
            return {"exit_code": -1, "output": "timeout", "timeout": True, "truncated": False}
        except asyncio.CancelledError:
            await terminate()
            raise
    except OSError:
        await terminate()
        raise
    finally:
        if job is not None:
            await asyncio.to_thread(job.close)
    text = raw.decode("utf-8", errors="replace")
    truncated = len(text) > truncate
    if truncated:
        if proc.returncode not in (0,):
            text = _truncate_command_failure(text, truncate, proc.returncode)
        else:
            text = truncate_output(
                text,
                truncate,
                hint="完整输出已归档；可缩小命令范围或读取相关文件继续。",
            )
    return {"exit_code": proc.returncode, "output": text, "timeout": False, "truncated": truncated}


def truncate_output(text: str, max_chars: int, hint: str = "") -> str:
    """B3-style bounded output with an explicit omission marker and next hint."""
    text = str(text or "")
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    head = text[:max_chars]
    omitted = len(text) - max_chars
    marker = f"\n\n[TRUNCATED: {omitted} chars omitted. total_chars={len(text)}."
    if hint:
        marker += f" {hint}"
    marker += "]"
    return head + marker


def _truncate_command_failure(text: str, max_chars: int, exit_code: int) -> str:
    """Keep exit/failing-test/assertion/error location evidence ahead of noise."""
    lines = text.splitlines()
    diagnostic_indices = [
        index for index, line in enumerate(lines)
        if any(marker in line.lower() for marker in (
            "failed", "failure", "assert", "error", "traceback", "✖", "not ok",
            "tests:", "test result", "exception", "expected", "actual", "exit code",
        ))
    ]
    diag_lines: list[str] = []
    used = 0
    diag_budget = max(int(max_chars * 0.55), 200)
    for index in diagnostic_indices:
        line = lines[index][:500]
        if used + len(line) + 1 > diag_budget:
            break
        diag_lines.append(line)
        used += len(line) + 1
    # Include nearby line context for the first assertion/error location.
    if diagnostic_indices and used + 500 < diag_budget:
        first = diagnostic_indices[0]
        for index in range(max(first - 2, 0), min(first + 4, len(lines))):
            line = lines[index][:500]
            if line not in diag_lines and used + len(line) + 1 <= diag_budget:
                diag_lines.append(line)
                used += len(line) + 1
    prefix = "failure evidence (exit={}):\n{}\n\n".format(exit_code, "\n".join(diag_lines)) if diag_lines else ""
    remaining = max(max_chars - len(prefix), 200)
    head = text[:remaining]
    omitted = max(len(text) - len(prefix) - len(head), 0)
    return (
        f"{prefix}{head}\n\n[TRUNCATED: {omitted} chars omitted. total_chars={len(text)}; "
        f"preserved exit_code={exit_code} and failure diagnostics first. Rerun a targeted test or inspect full archived evidence.]"
    )
