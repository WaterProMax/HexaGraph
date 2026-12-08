"""Read-only workspace tools and a structured review verdict."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.tools.sandbox import normalize_under
from app.workspace.gitops import _git_sync

# A revision, not a Git option. Rejects `--output=...` and any other flag.
_SAFE_GIT_REF = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./~^-]{0,79}$")


def _safe_git_ref(raw: str) -> str | None:
    ref = str(raw or "HEAD").strip()
    if not ref or ref.startswith("-") or "--" in ref or any(ch.isspace() for ch in ref):
        return None
    if not _SAFE_GIT_REF.fullmatch(ref):
        return None
    return ref


def _tool_spec(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


class ReadOnlyToolset:
    """Read files and diffs inside one worktree. No writes and no commands."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.specs = [
            _tool_spec("read_file", "Read a text file under the workspace.", {"path": {"type": "string"}}, ["path"]),
            _tool_spec("list_dir", "List a directory under the workspace.", {"path": {"type": "string"}}, []),
            _tool_spec(
                "git_diff",
                "Show the diff from a base commit to HEAD. Read-only.",
                {"base_ref": {"type": "string"}},
                [],
            ),
        ]

    async def execute(self, name: str, arguments: dict[str, Any] | None) -> Any:
        args = arguments or {}
        if name == "read_file":
            path = normalize_under(self.root, str(args.get("path") or ""))
            if not path.exists() or not path.is_file():
                return ""
            return path.read_text(encoding="utf-8", errors="replace")[:20000]
        if name == "list_dir":
            path = normalize_under(self.root, str(args.get("path") or "."))
            if not path.exists():
                return []
            return sorted(item.name for item in path.iterdir())
        if name == "git_diff":
            base = _safe_git_ref(str(args.get("base_ref") or "HEAD"))
            if base is None:
                return {"error": "base_ref 不是合法的只读引用"}
            code, out = _git_sync(self.root, "diff", "--end-of-options", base, "--")
            if code != 0 and base != "HEAD":
                code, out = _git_sync(self.root, "diff", "--end-of-options", "HEAD", "--")
            if code != 0:
                return {"error": out[:500] or "git diff 失败"}
            return out[:20000]
        return {"error": f"unknown tool {name}"}


class ReviewToolset(ReadOnlyToolset):
    """Read the workspace, then approve or request changes. Either verdict ends the round."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.review_finished = False
        self.review_result: dict[str, Any] | None = None
        self.specs = [
            *self.specs,
            _tool_spec(
                "approve_review",
                "Accept the change. Optional suggestions must be non-blocking.",
                {"summary": {"type": "string"}, "suggestions": {"type": "array"}},
                ["summary"],
            ),
            _tool_spec(
                "request_changes",
                "Ask the author to change the code. message is kept in full.",
                {"message": {"type": "string"}, "issues": {"type": "array"}},
                ["message"],
            ),
        ]

    async def execute(self, name: str, arguments: dict[str, Any] | None) -> Any:
        args = arguments or {}
        if name == "approve_review":
            suggestions = _suggestions(args.get("suggestions"))
            self.review_finished = True
            self.review_result = {
                "verdict": "pass",
                "issues": suggestions,
                "message": str(args.get("summary") or ""),
                "summary": str(args.get("summary") or ""),
            }
            return {"ok": True, "verdict": "pass"}
        if name == "request_changes":
            message = str(args.get("message") or "").strip()
            issues = _blocking_issues(args.get("issues"), message)
            self.review_finished = True
            self.review_result = {
                "verdict": "fail",
                "issues": issues,
                "message": message,
                "summary": message,
            }
            return {"ok": True, "verdict": "fail", "message": message}
        return await super().execute(name, args)


def _suggestions(raw: Any) -> list[dict[str, Any]]:
    items = raw if isinstance(raw, list) else []
    out: list[dict[str, Any]] = []
    for item in items:
        text = item.get("text") if isinstance(item, dict) else str(item)
        if str(text or "").strip():
            out.append({"text": str(text).strip(), "blocking": False, "severity": "minor", "kind": "建议"})
    return out


def _blocking_issues(raw: Any, message: str) -> list[dict[str, Any]]:
    items = raw if isinstance(raw, list) else []
    out: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str) and item.strip():
            out.append({"text": item.strip(), "blocking": True, "severity": "major", "kind": "缺陷"})
            continue
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or item.get("message") or "").strip()
        if not text:
            continue
        out.append(
            {
                "text": text,
                "blocking": bool(item.get("blocking", True)),
                "severity": str(item.get("severity") or "major"),
                "kind": str(item.get("kind") or "缺陷"),
            }
        )
    if not out and message:
        out.append({"text": message, "blocking": True, "severity": "major", "kind": "缺陷"})
    return out
