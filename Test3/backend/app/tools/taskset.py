from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.errors import CommandDenied, WriteDenied
from app.tools.command_policy import Classification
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
        permission: Callable[[list[str], Classification], Awaitable[bool]] | None = None,
        authorize: Callable[[], Awaitable[None] | None] | None = None,
        before_command: Callable[[], Awaitable[None]] | None = None,
        team_hub: Any | None = None,
        agent_ctx: dict[str, Any] | None = None,
        on_request_peer_fix: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self.root = root
        self.write_set = write_set
        self.whitelist = whitelist
        self.forbidden = list(forbidden or [])
        self.timeout = timeout
        self.env_allow = env_allow
        self.truncate = truncate
        self.on_denied = on_denied
        self.permission = permission
        self.authorize = authorize
        self.before_command = before_command
        self.team_hub = team_hub
        self.agent_ctx = dict(agent_ctx or {})
        self.on_request_peer_fix = on_request_peer_fix
        self.written: list[str] = []
        self.denied: list[str] = []
        self.denied_events: list[dict[str, Any]] = []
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
        if team_hub is not None:
            self.specs.extend(
                [
                    _tool_spec("list_team", "List active teammates and their tasks.", {}, []),
                    _tool_spec(
                        "read_team_notes",
                        "Read team board notes newer than since_seq.",
                        {"since_seq": {"type": "integer"}, "limit": {"type": "integer"}},
                        [],
                    ),
                    _tool_spec(
                        "post_team_note",
                        "Post a note on the shared team board.",
                        {
                            "topic": {"type": "string"},
                            "content": {"type": "string"},
                            "files": {"type": "array", "items": {"type": "string"}},
                        },
                        ["topic", "content"],
                    ),
                    _tool_spec(
                        "ask_peer",
                        "Ask another task or teammate a question. Does not block their work.",
                        {"target": {"type": "string"}, "question": {"type": "string"}},
                        ["target", "question"],
                    ),
                    _tool_spec(
                        "request_peer_fix",
                        "Ask an already merged task to fix a gap inside its own write set.",
                        {
                            "target_task": {"type": "string"},
                            "reason": {"type": "string"},
                            "expected_behavior": {"type": "string"},
                            "evidence": {"type": "string"},
                        },
                        ["target_task", "reason", "expected_behavior"],
                    ),
                ]
            )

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
        if name == "write_file":
            return self._write_file(str(args.get("path") or ""), str(args.get("content") or ""))
        if name == "run_command":
            cmd = self._command_args(args)
            try:
                from app.tools.sandbox import command_allowed

                if not command_allowed(cmd, self.whitelist, self.forbidden):
                    allowed_hint = ", ".join(self.whitelist[:10])
                    raise CommandDenied(f"命令不在白名单: {cmd}；允许的命令前缀: {allowed_hint}")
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
                    permission=self.permission,
                )
            except CommandDenied as exc:
                self.denied_events.append({"kind": "command", "error": str(exc)})
                if self.on_denied:
                    self.on_denied("command", " ".join(str(part) for part in cmd))
                return {
                    "ok": False,
                    "denied": True,
                    "denied_kind": "command",
                    "error": str(exc),
                }
        if name == "read_file":
            path = normalize_under(self.root, str(args.get("path") or ""))
            return path.read_text(encoding="utf-8") if path.exists() else ""
        if name == "list_dir":
            path = normalize_under(self.root, str(args.get("path") or "."))
            if not path.exists():
                return []
            return [p.name for p in path.iterdir()]
        if name in {"list_team", "read_team_notes", "post_team_note", "ask_peer", "request_peer_fix"}:
            return await self._team(name, args)
        return {"error": f"unknown tool {name}"}

    async def _team(self, name: str, args: dict[str, Any]) -> Any:
        hub = self.team_hub
        if hub is None:
            return {"ok": False, "error": "团队通道未开启"}
        run = hub.run
        ctx = dict(self.agent_ctx)
        if name == "list_team":
            return hub.list_team(run)
        if name == "read_team_notes":
            return hub.read_notes(run, since_seq=int(args.get("since_seq") or 0), limit=int(args.get("limit") or 20))
        if name == "post_team_note":
            files = args.get("files") if isinstance(args.get("files"), list) else []
            return hub.post_note(run, ctx, str(args.get("topic") or ""), str(args.get("content") or ""), [str(item) for item in files])
        if name == "ask_peer":
            stack = [str(item) for item in (ctx.get("call_stack") or [])]
            code = str(ctx.get("task_code") or "")
            if code and code not in stack:
                stack.append(code)
            return await hub.ask_peer(run, ctx, str(args.get("target") or ""), str(args.get("question") or ""), stack)
        if self.on_request_peer_fix is None:
            return {"ok": False, "error": "当前执行路径不能请求其他任务改文件"}
        stack = [str(item) for item in (ctx.get("call_stack") or [])]
        return await self.on_request_peer_fix(
            target_task=str(args.get("target_task") or ""),
            reason=str(args.get("reason") or ""),
            expected_behavior=str(args.get("expected_behavior") or ""),
            evidence=str(args.get("evidence") or ""),
            call_stack=stack,
        )

    def _write_file(self, rel: str, content: str) -> dict[str, Any]:
        try:
            path = normalize_under(self.root, rel)
            if not in_write_set(path, self.root, self.write_set):
                raise WriteDenied(f"写集外: {rel}；允许写入的路径仅限: {self.write_set}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            self.written.append(rel)
            return {"ok": True, "path": rel}
        except (WriteDenied, CommandDenied) as exc:
            self.denied.append(rel)
            self.denied_events.append({"kind": "write_set", "path": rel, "error": str(exc)})
            if self.on_denied:
                self.on_denied("write", rel)
            return {
                "ok": False,
                "denied": True,
                "denied_kind": "write_set",
                "path": rel,
                "allowed": list(self.write_set),
                "error": str(exc),
            }
