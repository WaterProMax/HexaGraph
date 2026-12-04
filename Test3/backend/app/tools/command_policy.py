from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Tier = Literal["A", "B", "C"]

_SHELL_META = set(";&|`$<>\n\r")
_DENY_BINARIES = {
    "pip",
    "pip3",
    "curl",
    "wget",
    "bash",
    "sh",
    "zsh",
    "fish",
    "cmd",
    "powershell",
    "pwsh",
    "git",
    "sudo",
    "rm",
    "chmod",
    "chown",
    "ssh",
    "scp",
}
_NODE_EVAL_FLAGS = {
    "-e",
    "--eval",
    "-p",
    "--print",
    "-r",
    "--require",
    "--import",
    "--input-type",
    "--experimental-loader",
    "--loader",
}
_NPM_INSTALL = {"install", "i", "ci", "add", "update", "up", "upgrade", "rebuild", "uninstall", "remove", "rm"}
_NPM_FORBIDDEN = {
    "exec",
    "x",
    "init",
    "create",
    "publish",
    "config",
    "set",
    "get",
    "login",
    "adduser",
    "token",
    "link",
    "cache",
    "pack",
    "explore",
    "edit",
    "bin",
    "root",
    "prefix",
}
_GREP_FLAGS = set("qnilcEFrRwvhHsx")
_SCRIPT_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9:_-]{0,63}$")
_TEST_OPS = {"-f", "-d", "-e", "-s", "-x"}
_A = "允许的测试或检查命令"
_C_RANGE = "不在允许的命令范围内"


@dataclass(frozen=True)
class Classification:
    tier: Tier
    reason: str
    summary: str = ""


def _basename(argv0: str) -> str:
    name = Path(argv0).name
    if name.lower().endswith(".exe"):
        name = name[:-4]
    return name.lower()


def _inside(workspace: Path, arg: str) -> bool:
    if not arg or arg.startswith("-") or "\\" in arg or ":" in arg.split("/")[0]:
        return False
    path = Path(arg)
    if path.is_absolute() or ".." in path.parts:
        return False
    try:
        return (workspace / path).resolve().is_relative_to(workspace.resolve())
    except OSError:
        return False


def _package_scripts(workspace: Path) -> dict[str, str]:
    try:
        data = json.loads((workspace / "package.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return {key: value for key, value in scripts.items() if isinstance(value, str)} if isinstance(scripts, dict) else {}


def _python_pip(bin_name: str, argv: list[str]) -> bool:
    return bin_name in {"python", "python3"} and len(argv) >= 3 and argv[1] == "-m" and argv[2] == "pip"


def _classify_python(argv: list[str]) -> Classification:
    if len(argv) >= 3 and argv[1] == "-m" and argv[2] in {"pytest", "ruff"}:
        return Classification("A", _A)
    return Classification("C", _C_RANGE)


def _node_eval(arg: str) -> bool:
    flag = arg.split("=", 1)[0]
    return flag in _NODE_EVAL_FLAGS


def _classify_node(argv: list[str], workspace: Path) -> Classification:
    if any(_node_eval(arg) for arg in argv[1:]):
        return Classification("C", _C_RANGE)
    if "--test" in argv[1:]:
        return Classification("A", _A)
    if "--check" in argv[1:]:
        index = argv.index("--check")
        if index + 1 < len(argv) and _inside(workspace, argv[index + 1]):
            return Classification("A", _A)
        return Classification("C", _C_RANGE)
    if len(argv) >= 2 and argv[1].endswith((".js", ".mjs", ".cjs")) and _inside(workspace, argv[1]):
        return Classification("B", "运行项目脚本需要确认", "运行项目脚本")
    return Classification("C", _C_RANGE)


def _classify_npm(argv: list[str], workspace: Path, *, check_scripts: bool = True) -> Classification:
    if len(argv) < 2:
        return Classification("C", _C_RANGE)
    sub = argv[1]
    if sub in {"test", "t"}:
        return Classification("A", _A)
    if sub == "run":
        if len(argv) < 3 or not _SCRIPT_NAME.fullmatch(argv[2]):
            return Classification("C", "脚本不存在")
        rest = argv[3:]
        if rest and rest[0] != "--":
            return Classification("C", _C_RANGE)
        if check_scripts and argv[2] not in _package_scripts(workspace):
            return Classification("C", "脚本不存在")
        return Classification("A", _A)
    if sub in _NPM_INSTALL:
        return Classification("B", "安装或更新依赖需要确认", "安装项目依赖(可能联网并执行安装脚本)")
    return Classification("C", _C_RANGE)


def _classify_npx(argv: list[str], workspace: Path) -> Classification:
    if len(argv) >= 3 and argv[1] == "--no-install":
        binary = argv[2]
        if binary and "/" not in binary and "\\" not in binary and not binary.startswith("-"):
            if (workspace / "node_modules" / ".bin" / binary).exists():
                return Classification("A", _A)
    return Classification("B", "下载并运行外部程序需要确认", "下载并运行外部程序")


def _classify_test(argv: list[str], workspace: Path) -> Classification:
    if len(argv) == 3 and argv[1] in _TEST_OPS and _inside(workspace, argv[2]):
        return Classification("A", _A)
    return Classification("C", _C_RANGE)


def _classify_grep(argv: list[str], workspace: Path) -> Classification:
    paths: list[str] = []
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg.startswith("-"):
            flags = arg[1:]
            if not flags or any(char not in _GREP_FLAGS for char in flags):
                return Classification("C", _C_RANGE)
            index += 1
            if "e" in flags:
                if index >= len(argv):
                    return Classification("C", _C_RANGE)
                index += 1
            continue
        paths.append(arg)
        index += 1
    if paths and all(_inside(workspace, path) for path in paths):
        return Classification("A", _A)
    return Classification("C", _C_RANGE)


def classify(argv: list[str], *, workspace: Path, check_scripts: bool = True) -> Classification:
    """纯函数：只读 workspace/package.json，不执行、不联网。"""
    if not argv or any(any(char in _SHELL_META for char in arg) for arg in argv):
        return Classification("C", "命令为空或包含 shell 控制字符")
    bin_name = _basename(argv[0])
    if bin_name in _DENY_BINARIES or _python_pip(bin_name, argv):
        return Classification("C", "不允许的系统命令")
    if bin_name in {"python", "python3"}:
        return _classify_python(argv)
    if bin_name == "pytest" or (bin_name == "ruff" and len(argv) > 1 and argv[1] == "check"):
        return Classification("A", _A)
    if bin_name == "node":
        return _classify_node(argv, workspace)
    if bin_name == "npm":
        return _classify_npm(argv, workspace, check_scripts=check_scripts)
    if bin_name == "npx":
        return _classify_npx(argv, workspace)
    if bin_name == "test":
        return _classify_test(argv, workspace)
    if bin_name == "grep":
        return _classify_grep(argv, workspace)
    return Classification("C", _C_RANGE)
