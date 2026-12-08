"""In-memory loop detector for one tool-using agent turn.

No filesystem or network access. The caller stops the tool loop when a signal
is returned; a normal edit followed by a rerun must not trip the detector.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from app.orchestrator.classify import failure_signature

StuckKind = Literal[
    "write_set_mismatch",
    "command_denied_loop",
    "repeat_call_loop",
    "no_progress_error_loop",
]


@dataclass(frozen=True)
class StuckSignal:
    kind: StuckKind
    summary: str
    denied_paths: list[str] = field(default_factory=list)
    repeated_error: str = ""


def _canonical(arguments: dict[str, Any]) -> str:
    return json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


class StuckDetector:
    """Identical collaboration calls still count. Different questions do not.

    ``ask_peer`` and ``request_peer_fix`` are ordinary tool calls: one or two
    distinct requests are progress, and three identical calls in a row are a
    ``repeat_call_loop``.
    """

    def __init__(self) -> None:
        self._write_paths: list[str] = []
        self._write_counts: Counter[str] = Counter()
        self._command_denials = 0
        self._successful_writes = 0
        self._recent: list[tuple[str, str]] = []
        self._command_failures: list[str] = []

    def observe_tool(self, name: str, arguments: dict[str, Any] | None, output: Any) -> StuckSignal | None:
        args = arguments if isinstance(arguments, dict) else {}
        self._recent.append((str(name or ""), _canonical(args)))
        if len(self._recent) > 3:
            self._recent = self._recent[-3:]
        payload = output if isinstance(output, dict) else {}
        denied = bool(payload.get("denied"))
        if name == "write_file" and payload.get("ok") is True and not denied:
            self._successful_writes += 1
            self._command_failures.clear()
        elif name == "write_file" and (
            denied or payload.get("denied_kind") == "write_set" or "写集外" in str(payload.get("error") or "")
        ):
            path = str(payload.get("path") or args.get("path") or "")
            self._write_paths.append(path)
            self._write_counts[path] += 1
        elif name == "run_command" and denied:
            self._command_denials += 1
        elif name == "run_command" and not denied:
            code = payload.get("exit_code")
            if code in (0, "0"):
                self._command_failures.clear()
            else:
                text = str(payload.get("output") if payload.get("output") is not None else payload.get("error") or "")
                self._command_failures.append(failure_signature(text))

        if self._write_paths and (
            any(count >= 2 for count in self._write_counts.values()) or len(self._write_paths) >= 3
        ):
            unique = list(dict.fromkeys(path for path in self._write_paths if path))
            return StuckSignal(
                kind="write_set_mismatch",
                summary="反复写入允许范围之外的文件，当前写集与任务不匹配",
                denied_paths=unique,
                repeated_error=self._write_paths[-1],
            )
        if self._command_denials >= 3 and self._successful_writes == 0:
            return StuckSignal(
                kind="command_denied_loop",
                summary="命令连续被拒绝，且没有成功写入文件",
                denied_paths=[],
                repeated_error="command_denied",
            )
        if len(self._recent) == 3 and self._recent[0] == self._recent[1] == self._recent[2]:
            return StuckSignal(
                kind="repeat_call_loop",
                summary="连续三次以相同参数调用同一工具，没有新的进展",
                denied_paths=[],
                repeated_error=self._recent[-1][0],
            )
        if (
            len(self._command_failures) >= 3
            and len(set(self._command_failures[-3:])) == 1
        ):
            return StuckSignal(
                kind="no_progress_error_loop",
                summary="同一错误连续出现三次，中间没有成功修改文件",
                denied_paths=[],
                repeated_error=self._command_failures[-1],
            )
        return None
