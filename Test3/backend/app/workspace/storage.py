from __future__ import annotations

import os
import string
from pathlib import Path
from typing import Any


def storage_parent(value: str | Path) -> Path:
    """Resolve a user-selected parent without inspecting Git or creating files."""
    try:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("请选择绝对路径")
        path = path.resolve()
        for ancestor in (path, *path.parents):
            if ancestor.exists() and not ancestor.is_dir():
                raise ValueError("保存位置必须是文件夹")
        return path
    except (OSError, RuntimeError) as exc:
        raise ValueError("无法访问保存位置，请检查路径和权限") from exc


def browse_storage(default_root: Path, value: str = "") -> dict[str, Any]:
    """List directories only; browsing never creates a workspace or invokes Git."""
    try:
        path = Path(value).expanduser() if value else default_root
        if not path.is_absolute():
            raise ValueError("请选择绝对路径")
        path = path.resolve()
        if not value:
            while not path.exists() and path != path.parent:
                path = path.parent
        if not path.is_dir():
            raise ValueError("文件夹不存在或无法访问")
        directories = []
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=True):
                        directories.append({"name": entry.name, "path": str(path / entry.name)})
                except OSError:
                    continue
                if len(directories) >= 500:
                    break
        directories.sort(key=lambda item: item["name"].casefold())
        reason = ""
        try:
            storage_parent(path)
        except ValueError as exc:
            reason = str(exc)
        roots = [Path.home()]
        if os.name == "nt":
            roots.extend(Path(f"{letter}:\\") for letter in string.ascii_uppercase if Path(f"{letter}:\\").is_dir())
        else:
            roots.append(Path("/"))
        return {
            "default_root": str(default_root), "path": str(path),
            "parent": str(path.parent) if path.parent != path else None,
            "roots": list(dict.fromkeys(str(root) for root in roots)),
            "directories": directories, "selectable": not reason, "reason": reason,
            "truncated": len(directories) >= 500,
        }
    except (OSError, RuntimeError) as exc:
        raise ValueError("无法读取文件夹，请检查路径和权限") from exc
