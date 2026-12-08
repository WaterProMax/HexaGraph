"""Compact read-only map of a workspace. No network and no extra packages."""

from __future__ import annotations

import ast
import re
from pathlib import Path

_IGNORE = {".git", "node_modules", "__pycache__", ".venv", ".pytest_cache", "dist", "build"}

_TS_EXPORT = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function|class|const)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
_ROUTE = re.compile(
    r"""(?:app|router|route)\.(?:get|post|put|patch|delete|use)\(\s*['"]([^'"]+)['"]""",
    re.IGNORECASE,
)
_PATH_ROUTE = re.compile(r"""\bpath\s*[:=]\s*['"](/[^'"]*)['"]""")


def build_repo_map(root: Path, *, max_chars: int = 3000, max_files: int = 120) -> str:
    """Return a truncated tree plus top-level symbols. Never raises on a bad file."""
    if max_chars <= 0 or max_files <= 0:
        return ""
    try:
        root = root.resolve()
    except OSError:
        return ""
    if not root.is_dir():
        return ""
    files: list[Path] = []
    try:
        candidates = sorted(path for path in root.rglob("*") if path.is_file())
    except OSError:
        return ""
    for path in candidates:
        try:
            parts = path.relative_to(root).parts
        except ValueError:
            continue
        if any(part in _IGNORE for part in parts):
            continue
        files.append(path)
        if len(files) >= max_files:
            break
    lines = ["tree:"]
    dirs = {"."}
    for path in files:
        parent = path.relative_to(root).parent.as_posix()
        if parent and parent != ".":
            dirs.add(parent)
    lines.extend(f"  {name}/" for name in sorted(dirs))
    lines.append("files:")
    for path in files:
        rel = path.relative_to(root).as_posix()
        symbols = _symbols(path)
        lines.append(f"- {rel}: {', '.join(symbols)}" if symbols else f"- {rel}")
        text = "\n".join(lines)
        if len(text) > max_chars:
            lines.pop()
            break
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 1] + "…"
    return text


def _symbols(path: Path) -> list[str]:
    suffix = path.suffix.lower()
    try:
        source = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    if suffix == ".py":
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return []
        names: list[str] = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                names.append(f"class {node.name}")
            elif isinstance(node, ast.AsyncFunctionDef):
                names.append(f"async def {node.name}")
            elif isinstance(node, ast.FunctionDef):
                names.append(f"def {node.name}")
        return names[:12]
    if suffix in {".ts", ".tsx", ".js", ".jsx"}:
        names = [match.group(1) for match in _TS_EXPORT.finditer(source)][:8]
        routes = [match.group(1) for match in _ROUTE.finditer(source)][:6]
        routes.extend(match.group(1) for match in list(_PATH_ROUTE.finditer(source))[:4])
        symbols = [f"export {name}" for name in names]
        symbols.extend(f"route {route}" for route in routes)
        return symbols[:12]
    return []
