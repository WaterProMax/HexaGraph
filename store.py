"""数据存储层：基于 JSON 文件的简单持久化实现（仅使用标准库）。

接口（C1）：
- ensure_data_file(data_path=None) -> Path
- load_items(data_path=None) -> list[dict]
- save_items(items, data_path=None) -> None
- add_item(item, data_path=None) -> dict
- get_item(item_id, data_path=None) -> dict | None
- mark_found(item_id, data_path=None) -> bool
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

DEFAULT_DATA_PATH = Path(__file__).resolve().parent / "data" / "items.json"

STATUS_OPEN = "open"
STATUS_FOUND = "found"


def _resolve_path(data_path: str | os.PathLike[str] | None) -> Path:
    """把可选的 data_path 参数解析为 Path，默认 data/items.json。"""
    if data_path is None:
        return DEFAULT_DATA_PATH
    return Path(data_path)


def ensure_data_file(data_path: str | os.PathLike[str] | None = None) -> Path:
    """确保数据文件存在；不存在时创建父目录并写入空列表。返回文件路径。"""
    path = _resolve_path(data_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        _atomic_write(path, [])
    return path


def _atomic_write(path: Path, items: list[dict[str, Any]]) -> None:
    """先写临时文件，再用 os.replace 原子替换目标文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(items, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_items(data_path: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """读取全量记录。文件缺失或内容损坏时返回空列表并重建文件。"""
    path = _resolve_path(data_path)
    if not path.exists():
        ensure_data_file(path)
        return []
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        _atomic_write(path, [])
        return []
    if not isinstance(data, list):
        _atomic_write(path, [])
        return []
    return [item for item in data if isinstance(item, dict)]


def save_items(
    items: Iterable[dict[str, Any]],
    data_path: str | os.PathLike[str] | None = None,
) -> None:
    """整体重写数据文件（原子替换）。"""
    path = _resolve_path(data_path)
    _atomic_write(path, list(items))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def add_item(
    item: dict[str, Any],
    data_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """新增一条记录：生成唯一 id 与 created_at，补齐 status=open 后持久化。"""
    path = _resolve_path(data_path)
    items = load_items(path)
    record: dict[str, Any] = dict(item)
    record["id"] = uuid.uuid4().hex
    record["created_at"] = _now_iso()
    record.setdefault("status", STATUS_OPEN)
    items.append(record)
    save_items(items, path)
    return record


def get_item(
    item_id: str,
    data_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """按 id 查询记录，不存在返回 None。"""
    for item in load_items(data_path):
        if item.get("id") == item_id:
            return item
    return None


def mark_found(
    item_id: str,
    data_path: str | os.PathLike[str] | None = None,
) -> bool:
    """把指定记录状态置为 found 并持久化；不存在返回 False。"""
    path = _resolve_path(data_path)
    items = load_items(path)
    for item in items:
        if item.get("id") == item_id:
            item["status"] = STATUS_FOUND
            save_items(items, path)
            return True
    return False