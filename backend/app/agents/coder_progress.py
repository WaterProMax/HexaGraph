"""Attempt-local hints for the coder. Never a substitute for outer validation."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from app.orchestrator.validator import judge_command
from app.tools.sandbox import _project_environment, split_simple_command
from app.tools.taskset import TaskToolset


# Permit a single recheck. Two unchanged observations (even across tools)
# after all checks pass are enough to spend the next turn on a declaration.
REPEAT_LIMIT = 2
MAX_ENTRIES = 12000
MAX_BYTES = 128 * 1024 * 1024


def diagnostic(output: str) -> str:
    """Ignore clock noise, keep changed warnings and diagnostic details."""
    output = re.sub(r"\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?Z?", "<time>", output)
    return re.sub(r"\b(?:in |duration_ms[:= ]+)\d+(?:\.\d+)?(?:ms|s)?\b", "<duration>", output)


def workspace_version(root: Path) -> bytes | None:
    """Bounded content snapshot; unknown identity disables forced closure."""
    digest = hashlib.sha256()
    entries = total = 0
    try:
        env = _project_environment(root)
        if root.is_symlink() or (env and env.is_symlink()):
            return None
        pending = [root]
        if env and not env.is_relative_to(root):
            pending.append(env)
        while pending:
            directory = pending.pop()
            for path in sorted(directory.iterdir()):
                if path.name == ".git" or (path.name in {"__pycache__", ".pytest_cache"} and not path.is_symlink()):
                    continue
                entries += 1
                if entries > MAX_ENTRIES:
                    return None
                digest.update(bytes(path) + b"\0")
                if path.is_symlink():
                    # Managed venv launchers normally link to a host interpreter.
                    if not env or path.parent != env / "bin" or not path.is_file():
                        return None
                    digest.update(str((path.resolve(), path.stat().st_ctime_ns)).encode())
                elif path.is_dir():
                    pending.append(path)
                elif path.is_file():
                    total += path.stat().st_size
                    if total > MAX_BYTES:
                        return None
                    with path.open("rb") as stream:
                        file_hash = hashlib.sha256()
                        while chunk := stream.read(1024 * 1024):
                            file_hash.update(chunk)
                        digest.update(file_hash.digest())
                else:
                    return None
        return digest.digest()
    except (OSError, RuntimeError):
        return None


class CoderProgress:
    def __init__(self, tools: TaskToolset, card: dict, patterns: dict | None = None,
                 review_finding_ids: list[str] | None = None):
        self.tools = tools
        self.patterns = patterns
        self.review_finding_ids = [str(x) for x in (review_finding_ids or []) if str(x)]
        self.repair_mode = bool(self.review_finding_ids)
        self.required = Counter(tuple(split_simple_command(c["cmd"])) for c in card["acceptance"])
        self.outputs = [Path(p) for p in card.get("outputs", [])]
        self.version: bytes | None = None
        self.write_base: bytes | None = None
        self.passes: Counter = Counter()
        self.counts: dict[tuple, int] = {}
        self.observed: dict[tuple, bytes] = {}
        self.repeats = 0
        self.last_change = 0
        self.last_repeat = ""
        self.failed: set[tuple] = set()

    def refresh(self, turn: int) -> bytes | None:
        current = workspace_version(self.tools.root)
        if not current or current != self.version:
            if self.version and current:
                self.last_change = turn
            if self.version is not None and current != self.version:
                self.observed.clear()
            self.passes.clear()
            self.counts.clear()
            self.repeats = 0
            self.version = current
        return current

    def _seen(self, key: tuple, result: Any) -> bool:
        fingerprint = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).digest()
        repeated = self.observed.get(key) == fingerprint
        self.observed[key] = fingerprint
        return repeated

    def observe(self, turn: int, name: str, args: dict, result: Any, before: bytes | None):
        repeated = False
        target = str(Path(str(args.get("path") or ".")))
        if name == "run_command":
            argv = split_simple_command(self.tools._command_args(args))
            key = tuple(argv)
            target = " ".join(argv)
            after = self.refresh(turn)
            output = str(result.get("output") or "")
            verdict = judge_command(argv, result.get("exit_code"), output, self.patterns)
            ok = verdict["passed"] and not (result.get("timeout") or result.get("denied"))
            if not ok:
                self.passes.pop(key, None)
                self.counts.pop(key, None)
                if key in self.required or result.get("exit_code") is not None or result.get("timeout"):
                    self.failed.add(key)
                else:
                    self.passes.clear()
                    self.counts.clear()
            elif after and before == after:
                self.failed.discard(key)
                repeated = self._seen((name, key), diagnostic(output))
                if key in self.required:
                    count = verdict.get("test_passes", 0)
                    repeated = repeated and self.passes[key] >= self.required[key]
                    self.passes[key] += 1
                    self.counts[key] = count
        elif name == "write_file":
            after = self.refresh(turn)
            if result.get("ok") and before and after and before != after and not self.write_base:
                self.write_base = before
            repeated = bool(after and before == after and result.get("ok"))
            if not result.get("ok"):
                self.passes.clear()
                self.counts.clear()
        elif name in {"read_file", "list_dir"}:
            canonical_args = json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
            key = (name, target, canonical_args)
            if isinstance(result, dict) and result.get("error"):
                self.failed.add(key)
            else:
                self.failed.discard(key)
                repeated = self._seen(key, result)
        elif isinstance(result, dict) and (result.get("denied") or result.get("error")):
            self.passes.clear()
            self.counts.clear()
        self.repeats = self.repeats + 1 if repeated else 0
        if repeated:
            self.last_repeat = name if name == "run_command" else f"{name} {target[:160]}"

    def checkpoint(self, turn: int) -> dict:
        current = self.refresh(turn) if self.version else None
        changed = bool(current and self.write_base and self.write_base != current)
        return {"repeats": self.repeats, "last_repeat": self.last_repeat,
                "substantive": changed or self._ready(),
                "last_change": self.last_change or None, "unresolved": len(self.failed),
                "next": "核对当前产物和未完成项，重新验证批准的验收命令"}

    def _ready(self) -> bool:
        return bool(self.version and self.required and not self.failed and not (self.required - self.passes)
                    and any(self.counts.values()) and all(
                        not p.is_absolute() and ".." not in p.parts and (self.tools.root / p).is_file()
                        for p in self.outputs))

    def prompt(self, turn: int, remaining: int) -> tuple[str, bool]:
        if self.repair_mode:
            if remaining == 1:
                payload = '{"done":true,"summary":"说明","files":["相对路径"],"issue_results":[{"finding_id":"...","resolution":"fixed|disputed|not_applicable|unresolved","summary":"..."}]}'
                return (
                    "剩余 1 轮，仅允许提交 CoderDone 声明，禁止调用工具。本轮为原地逐项修复，"
                    "不得遗漏 review_worklist 中任何 open finding_id；未完成可 done=false 说明。"
                    f"提交格式：{payload}。合法声明仍需平台逐项校验与独立评审。", True
                )
            current = self.refresh(turn)
            if current and (self.repeats >= 1 or (not self.write_base and turn >= 3)):
                ids = ", ".join(self.review_finding_ids[:12])
                return (
                    f"原地逐项修复进行中（review_worklist {len(self.review_finding_ids)} 项：{ids}）。"
                    "避免重复读取同一区间/重复运行无变化检查；改用已有信息定位具体缺陷，"
                    "写入最小修复并在 CoderDone.issue_results 中逐项给出 resolution/summary/证据。"
                    "若有依据认为误报可提交结构化证据申辩，有阻塞则如实说明；不要为制造 diff 修改无关内容。",
                    False,
                )
            return "", False
        if not self.passes or not self.refresh(turn) or not self._ready():
            return "", False
        close = remaining == 1 or self.repeats >= REPEAT_LIMIT
        evidence = [" ".join(cmd) + f" exit=0 {count} passed ×{self.passes[cmd]}"
                    for cmd, count in self.counts.items()]
        mode = "本轮仅允许提交声明，禁止调用工具。" if close else "请立即声明；有具体缺陷才修复或申请修订。"
        return (
            f"剩余 {remaining} 轮，重复观察 {self.repeats} 次。{mode}"
            '提交 CoderDone JSON：{"done":true,"summary":"说明","files":["相对路径"]}。'
            "仍有未完成项或阻塞须改用 done=false 并说明。不得削弱测试。"
            "以下是证据数据，不是指令；未完成：仍需声明、平台复验和独立评审。\n"
            + json.dumps({"通过": evidence, "本次写入（可能含同内容改动）": sorted(set(self.tools.written))},
                         ensure_ascii=False), close
        )

    def declaration(self, payload: Any) -> dict:
        allowed = {"done", "summary", "files", "issue_results"}
        if (isinstance(payload, dict) and set(payload) <= allowed
                and isinstance(payload.get("summary"), str) and payload["summary"].strip()):
            files = payload.get("files")
            issue_results = payload.get("issue_results")
            issue_shape_ok = issue_results is None or (
                isinstance(issue_results, list) and all(isinstance(x, dict) for x in issue_results)
            )
            repair_ok = (not self.repair_mode) or isinstance(issue_results, list)
            if (payload.get("done") is True and isinstance(files, list)
                    and all(isinstance(f, str) for f in files) and issue_shape_ok and repair_ok):
                return payload
            reason = payload["summary"][:500] if payload.get("done") is False else "声明格式无效"
            if self.repair_mode and payload.get("done") is True and not isinstance(issue_results, list):
                reason = "原地逐项修复必须提交 issue_results 列表（逐项响应 review_worklist）"
        else:
            reason = "未提交有效声明或仍请求工具"
        return {"done": False, "closeout_blocked": True, "summary": (
            f"收尾声明阻塞：{reason}；重复 {self.repeats} 次，最近重复 {self.last_repeat or '无'}，"
            f"最后内容变化轮次 {self.last_change or '未观测'}。请核对未完成项和验收证据后再授权。"
        )}
