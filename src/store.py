"""M1 待办记录存储实现。

本模块实现 M1 对外契约 C1–C5，数据目录由启动参数指定，记录以 JSON 文件
持久化到该目录下的 ``todos.json``。

契约摘要（见 DESIGN.json）：
- C1 ``list_todos()`` -> list[dict]，每条含 id、title、done
- C2 ``add_todo(title)`` -> dict；空白标题抛 ``ValidationError``（对应 400）
- C3 ``update_title(id, title)`` -> dict；id 不存在抛 ``NotFoundError``（对应 404）
- C4 ``set_done(id, done)`` -> dict；id 不存在抛 ``NotFoundError``（对应 404）
- C5 ``delete_todo(id)`` -> bool；id 不存在抛 ``NotFoundError``（对应 404）
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

__all__ = [
    "NotFoundError",
    "StoreError",
    "TodoStore",
    "ValidationError",
    "create_store",
]

DATA_FILE_NAME = "todos.json"


class StoreError(Exception):
    """存储层错误基类。"""


class ValidationError(StoreError):
    """输入不合法（对应 HTTP 400），例如空白标题。"""


class NotFoundError(StoreError):
    """记录不存在（对应 HTTP 404）。"""


def _normalize_title(title: Any) -> str:
    """校验并规范化标题：必须是含非空白字符的字符串。"""
    if not isinstance(title, str):
        raise ValidationError("标题必须是字符串")
    normalized = title.strip()
    if not normalized:
        raise ValidationError("标题不能为空")
    return normalized


class TodoStore:
    """待办记录存储。

    数据目录通过构造参数 ``data_dir`` 指定，由启动参数传入；记录持久化到
    ``<data_dir>/todos.json``，每次写入后立即落盘。
    """

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_file = self.data_dir / DATA_FILE_NAME

    # --- 持久化辅助 -------------------------------------------------------
    def _load(self) -> list[dict[str, Any]]:
        """从磁盘读取全部记录；文件不存在时返回空列表。"""
        if not self.data_file.exists():
            return []
        try:
            raw = self.data_file.read_text(encoding="utf-8")
        except OSError as exc:  # pragma: no cover - 磁盘异常
            raise StoreError(f"读取数据文件失败: {exc}") from exc
        if not raw.strip():
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise StoreError(f"数据文件格式损坏: {exc}") from exc
        if not isinstance(data, list):
            raise StoreError("数据文件格式损坏: 顶层应为列表")
        todos: list[dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict):
                raise StoreError("数据文件格式损坏: 记录应为对象")
            todos.append(
                {
                    "id": str(item.get("id", "")),
                    "title": str(item.get("title", "")),
                    "done": bool(item.get("done", False)),
                }
            )
        return todos

    def _save(self, todos: list[dict[str, Any]]) -> None:
        """原子写入全部记录到磁盘。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(todos, ensure_ascii=False, indent=2)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self.data_dir), prefix=".todos-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.data_file)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:  # pragma: no cover - 清理失败忽略
                pass
            raise

    @staticmethod
    def _find(todos: list[dict[str, Any]], todo_id: str) -> dict[str, Any]:
        for todo in todos:
            if todo["id"] == todo_id:
                return todo
        raise NotFoundError(f"待办记录不存在: {todo_id}")

    # --- C1 ---------------------------------------------------------------
    def list_todos(self) -> list[dict[str, Any]]:
        """返回当前全部待办记录（按创建顺序）。"""
        return [dict(todo) for todo in self._load()]

    # --- C2 ---------------------------------------------------------------
    def add_todo(self, title: str) -> dict[str, Any]:
        """新增待办记录；空白标题抛 ``ValidationError``。"""
        normalized = _normalize_title(title)
        todos = self._load()
        todo = {"id": uuid.uuid4().hex, "title": normalized, "done": False}
        todos.append(todo)
        self._save(todos)
        return dict(todo)

    # --- C3 ---------------------------------------------------------------
    def update_title(self, todo_id: str, title: str) -> dict[str, Any]:
        """更新指定记录标题；id 不存在抛 ``NotFoundError``。"""
        normalized = _normalize_title(title)
        todos = self._load()
        todo = self._find(todos, todo_id)
        todo["title"] = normalized
        self._save(todos)
        return dict(todo)

    # --- C4 ---------------------------------------------------------------
    def set_done(self, todo_id: str, done: bool) -> dict[str, Any]:
        """设置指定记录完成状态；id 不存在抛 ``NotFoundError``。"""
        todos = self._load()
        todo = self._find(todos, todo_id)
        todo["done"] = bool(done)
        self._save(todos)
        return dict(todo)

    # --- C5 ---------------------------------------------------------------
    def delete_todo(self, todo_id: str) -> bool:
        """删除指定记录；id 不存在抛 ``NotFoundError``。"""
        todos = self._load()
        todo = self._find(todos, todo_id)
        todos.remove(todo)
        self._save(todos)
        return True


def create_store(data_dir: str | Path | None = None) -> TodoStore:
    """按数据目录创建存储实例。

    ``data_dir`` 为空时使用当前工作目录下的 ``data`` 目录作为默认值；
    正式启动时应由启动参数显式指定。
    """
    if data_dir is None:
        data_dir = Path.cwd() / "data"
    return TodoStore(data_dir)
