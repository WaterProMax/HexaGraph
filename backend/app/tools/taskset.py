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


class RevisionAlreadyAuthorized(ValueError):
    """A duplicate local-revision request is denied; the existing write/check is enough."""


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
        read_only: bool = False,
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
        self.read_only = bool(read_only)
        self.revision_denials = 0
        self.document_searches = 0
        self.written: list[str] = []
        self.denied: list[str] = []
        self.specs: list[dict[str, Any]] = []
        if not self.read_only:
            self.specs.append(_tool_spec(
                "write_file",
                "Write a text file inside the task write_set. Never write a truncated read_file segment back as the whole file.",
                {"path": {"type": "string"}, "content": {"type": "string"}},
                ["path", "content"],
            ))
        self.specs.extend([
            _tool_spec(
                "run_command",
                "Run a whitelisted command in the task workspace. Large output is clearly marked truncated; failure diagnostics/exit code are preserved.",
                {
                    "cmd": {"type": "array", "items": {"type": "string"}},
                    "command": {"type": "array", "items": {"type": "string"}},
                },
                ["cmd"],
            ),
            _tool_spec(
                "read_file",
                "Read a UTF-8 text file under the task workspace. For large files use offset (character index, default 0) and limit (characters, bounded); the result reports total_chars and next_offset for the next segment.",
                {
                    "path": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0, "description": "Character offset to start reading from; default 0."},
                    "limit": {"type": "integer", "minimum": 1, "description": "Maximum characters to return in this segment; bounded by the tool limit."},
                },
                ["path"],
            ),
            _tool_spec(
                "list_dir",
                "List entries in a directory under the task workspace. Large listings are truncated with a count hint.",
                {"path": {"type": "string"}},
                [],
            ),
        ])

        if request_revision and not self.read_only:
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
            except RevisionAlreadyAuthorized as exc:
                self.revision_denials += 1
                if self.revision_denials >= 3:
                    raise SearchStalled(f"修订申请连续未通过，已停止重复请求。{str(exc)[:300]}。问题依据：{str(args.get('reason') or '')[:600]}") from exc
                return {"ok": False, "error": str(exc), "denied": True,
                        "recovery": "该测试文件已在写集中授权，等价验收命令也已存在；请直接用 write_file 修复现有文件，再运行任务卡原验收命令，无需再申请任务修订。"}
            except ValueError as exc:
                self.revision_denials += 1
                if self.revision_denials >= 3:
                    raise SearchStalled(f"修订申请连续未通过，已停止重复请求。{str(exc)[:300]}。问题依据：{str(args.get('reason') or '')[:600]}") from exc
                return {"ok": False, "error": str(exc), "denied": True,
                        "recovery": "已有输入实现不兼容时用 contract_repair，指定直接输入 path、新回归 test_file 和 description。不要重复相同请求。"}
            raise TaskRevisionRequested(str(args["reason"]))
        if name == "write_file":
            if self.read_only:
                self.denied.append(str(args.get("path") or ""))
                if self.on_denied:
                    self.on_denied("write", str(args.get("path") or ""))
                return {"ok": False, "error": "只读角色禁止写文件", "denied": True,
                        "error_category": "read_only_role_denied"}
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
                import shutil
                import tempfile

                data_dir = tempfile.mkdtemp(prefix="hexagraph-task-data-")
                try:
                    return await run_command(
                        cmd,
                        cwd=self.root,
                        whitelist=self.whitelist,
                        timeout=self.timeout,
                        env_allow=self.env_allow,
                        truncate=self.truncate,
                        forbidden=self.forbidden,
                        extra_env={"HEXAGRAPH_DATA_DIR": data_dir},
                    )
                finally:
                    shutil.rmtree(data_dir, ignore_errors=True)
            except CommandDenied as exc:
                if self.on_denied:
                    self.on_denied("command", " ".join(str(part) for part in cmd))
                return {"ok": False, "error": str(exc), "denied": True,
                        "error_category": "command_policy_denied", "allowed_commands": self.whitelist,
                        "write_set": self.write_set,
                        "recovery": "Use an approved test file with node --test; if its path is outside write_set, call request_task_revision. Approval never expands the command whitelist."}
        if name == "read_file":
            path = normalize_under(self.root, str(args.get("path") or ""))
            if not path.exists():
                return ""
            return self._read_text_file(str(args.get("path") or ""), path, args)
        if name == "list_dir":
            path = normalize_under(self.root, str(args.get("path") or "."))
            if not path.exists():
                return []
            entries = sorted(p.name for p in path.iterdir())
            cap = max(50, min(int(self.truncate or 8000), 500))
            if len(entries) > cap:
                remaining = len(entries) - cap
                return entries[:cap] + [f"[TRUNCATED: {remaining} more entries omitted. Narrow the path or use read_file.]"]
            return entries
        return {"error": f"unknown tool {name}"}

    def _read_text_file(self, rel: str, path: Path, args: dict[str, Any]) -> str:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return {"ok": False, "error": f"read_file_failed: {exc}"}
        total = len(text)
        segment_cap = max(1000, min(int(self.truncate or 8000), 16000))
        try:
            offset = max(int(args.get("offset") or 0), 0)
            limit_raw = args.get("limit")
            limit = int(limit_raw) if limit_raw is not None else segment_cap
        except (TypeError, ValueError):
            return {"ok": False, "error": "offset/limit 必须是整数"}
        if limit <= 0:
            return {"ok": False, "error": "limit 必须大于 0"}
        limit = min(limit, segment_cap)
        if offset == 0 and total <= limit:
            return text
        if offset >= total:
            return f"[read_file path={rel} offset={offset} total_chars={total}: end of file; no more content]"
        end = min(offset + limit, total)
        segment = text[offset:end]
        next_offset = end if end < total else None
        header = (
            f"[read_file path={rel} offset={offset} end={end} total_chars={total} "
            f"remaining={total - end} next_offset={next_offset if next_offset is not None else 'none'}]"
        )
        footer = (
            f"[segment end; next_offset={next_offset}]"
            if next_offset is not None
            else "[segment end; end of file]"
        )
        return f"{header}\n{segment}\n{footer}"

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
