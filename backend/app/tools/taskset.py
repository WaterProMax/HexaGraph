from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.errors import CommandDenied, WriteDenied
from app.tools.sandbox import in_write_set, normalize_under, run_command, split_simple_command


def _tool_spec(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


class SearchStalled(Exception):
    """Repeated plan lookups stopped before exhausting the tool budget."""


class TaskRevisionRequested(Exception):
    """A bounded proposal needs a human decision; never an execution grant."""


class TaskToolset:
    def __init__(
        self,
        root: Path,
        write_set: list[str],
        *,
        whitelist: list[str],
        timeout: int,
        env_allow: list[str],
        truncate: int,
        on_denied: Callable[[str, str], None] | None = None,
        forbidden: list[str] | None = None,
        authorize: Callable[[], Awaitable[None] | None] | None = None,
        before_command: Callable[[], Awaitable[None]] | None = None,
        request_revision: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.root = root
        self.write_set = write_set
        self.whitelist = whitelist
        self.forbidden = list(forbidden or [])
        self.timeout = timeout
        self.env_allow = env_allow
        self.truncate = truncate
        self.on_denied = on_denied
        self.authorize = authorize
        self.before_command = before_command
        self.request_revision = request_revision
        self.revision_denials = 0
        self.document_searches = 0
        self.written: list[str] = []
        self.denied: list[str] = []
        self.specs = [
            _tool_spec(
                "write_file",
                "Write a text file inside the task write_set.",
                {"path": {"type": "string"}, "content": {"type": "string"}},
                ["path", "content"],
            ),
            _tool_spec(
                "run_command",
                "Run a whitelisted command in the task workspace.",
                {
                    "cmd": {"type": "array", "items": {"type": "string"}},
                    "command": {"type": "array", "items": {"type": "string"}},
                },
                ["cmd"],
            ),
            _tool_spec(
                "read_file",
                "Read a text file under the task workspace.",
                {"path": {"type": "string"}},
                ["path"],
            ),
            _tool_spec(
                "list_dir",
                "List entries in a directory under the task workspace.",
                {"path": {"type": "string"}},
                [],
            ),
        ]

        if request_revision:
            self.specs.append(_tool_spec("request_task_revision", "Propose a local task-card correction and stop for human approval. Never changes permissions immediately.", {
                "reason": {"type": "string"}, "description": {"type": "string"},
                "input_file": {"type": "string", "description": "Optional exact source input from a completed direct dependency"},
                "contract_repair": {"type": "object", "description": "Existing direct input fails integration. Ask its producer to fix it; do not change consumer permissions.",
                    "properties": {key: {"type": "string"} for key in ("path", "test_file", "description")},
                    "required": ["path", "test_file", "description"]},
                "provider_repair": {"type": "object", "description": "Missing upstream interface implementation",
                    "properties": {key: {"type": "string"} for key in ("interface", "path", "test_file", "description")},
                    "required": ["interface", "path", "test_file", "description"]},
                "test_file": {"type": "string", "description": "One concrete project-local JS or Python test file under tests/ or test/"},
            }, ["reason", "description", "test_file"]))

    @staticmethod
    def _command_args(args: dict[str, Any]) -> list[str]:
        """兼容模型传命令的三种写法：数组、JSON 字符串数组、空白分隔的普通字符串。"""
        raw: Any = args.get("cmd") or args.get("command") or []
        if isinstance(raw, list):
            return [str(part) for part in raw]
        text = str(raw).strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                return [str(part) for part in parsed]
        return split_simple_command([text]) if text else []

    async def execute(self, name: str, arguments: dict[str, Any] | None) -> Any:
        if self.authorize:
            authorization = self.authorize()
            if inspect.isawaitable(authorization):
                await authorization
        args = arguments or {}
        if name == "request_task_revision" and self.request_revision:
            try:
                self.request_revision(args)
            except ValueError as exc:
                self.revision_denials += 1
                if self.revision_denials >= 3:
                    raise SearchStalled(f"修订申请连续未通过，已停止重复请求。{str(exc)[:300]}。问题依据：{str(args.get('reason') or '')[:600]}") from exc
                return {"ok": False, "error": str(exc), "denied": True,
                        "recovery": "已有输入实现不兼容时用 contract_repair，指定直接输入 path、新回归 test_file 和 description。不要重复相同请求。"}
            raise TaskRevisionRequested(str(args["reason"]))
        if name == "write_file":
            return self._write_file(str(args.get("path") or ""), str(args.get("content") or ""))
        if name == "run_command":
            cmd = self._command_args(args)
            try:
                from app.tools.sandbox import command_allowed

                if not command_allowed(cmd, self.whitelist, self.forbidden):
                    raise CommandDenied(f"命令不在白名单: {cmd}")
                if self.request_revision and cmd[0] in {"grep", "rg"} and any(
                    part.replace("\\", "/").rsplit("/", 1)[-1].lower() in {"plan.json", "design.json", "spec.json"}
                    for part in cmd[1:]
                ):
                    self.document_searches += 1
                    if self.document_searches >= 8:
                        raise SearchStalled("已停止重复检索计划与设计文档。请核对上游接口实现、依赖和写入范围后再重试。")
                    if self.document_searches >= 4:
                        return {"ok": False, "error": "请停止翻查计划。以本轮 task_card 和 interfaces 为准，直接实现或提交上游补修申请。"}
                elif cmd[0] not in {"grep", "rg"}:
                    self.document_searches = 0
                if self.before_command:
                    await self.before_command()
                return await run_command(
                    cmd,
                    cwd=self.root,
                    whitelist=self.whitelist,
                    timeout=self.timeout,
                    env_allow=self.env_allow,
                    truncate=self.truncate,
                    forbidden=self.forbidden,
                )
            except CommandDenied as exc:
                if self.on_denied:
                    self.on_denied("command", " ".join(str(part) for part in cmd))
                return {"ok": False, "error": str(exc), "denied": True,
                        "error_category": "command_policy_denied", "allowed_commands": self.whitelist,
                        "write_set": self.write_set,
                        "recovery": "Use an approved test file with node --test; if its path is outside write_set, call request_task_revision. Approval never expands the command whitelist."}
        if name == "read_file":
            path = normalize_under(self.root, str(args.get("path") or ""))
            return path.read_text(encoding="utf-8") if path.exists() else ""
        if name == "list_dir":
            path = normalize_under(self.root, str(args.get("path") or "."))
            if not path.exists():
                return []
            return [p.name for p in path.iterdir()]
        return {"error": f"unknown tool {name}"}

    def _write_file(self, rel: str, content: str) -> dict[str, Any]:
        try:
            path = normalize_under(self.root, rel)
            if not in_write_set(path, self.root, self.write_set):
                self.denied.append(rel)
                if self.on_denied:
                    self.on_denied("write", rel)
                raise WriteDenied(f"写集外: {rel}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            self.document_searches = 0
            self.revision_denials = 0
            self.written.append(rel)
            return {"ok": True, "path": rel}
        except (WriteDenied, CommandDenied) as exc:
            self.denied.append(rel)
            if self.on_denied:
                self.on_denied("write", rel)
            return {"ok": False, "error": str(exc), "denied": True, "error_category": "write_scope_denied",
                    "write_set": self.write_set, "recovery": "Request a local task revision for a concrete test file; do not retry the same denied write."}
