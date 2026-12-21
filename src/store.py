"""M1 待办记录存储接口桩。

本模块定义 M1 对外契约 C1–C5 的接口形状与错误类型，数据目录由启动参数指定。
当前阶段（脚手架）只提供接口桩：不实现任何持久化逻辑，所有读写方法均抛出
``NotImplementedError``，由后续实现任务（T-02）填充。

契约摘要（见 DESIGN.json）：
- C1 ``list_todos()`` -> list[dict]，每条含 id、title、done
- C2 ``add_todo(title)`` -> dict；空白标题抛 ``ValidationError``（对应 400）
- C3 ``update_title(id, title)`` -> dict；id 不存在抛 ``NotFoundError``（对应 404）
- C4 ``set_done(id, done)`` -> dict；id 不存在抛 ``NotFoundError``（对应 404）
- C5 ``delete_todo(id)`` -> bool；id 不存在抛 ``NotFoundError``（对应 404）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Union

__all__ = [
    "StoreError",
    "ValidationError",
    "NotFoundError",
    "TodoStore",
    "create_store",
]


class StoreError(Exception):
    """存储层错误基类。"""


class ValidationError(StoreError):
    """输入不合法（对应 HTTP 400），例如空白标题。"""


class NotFoundError(StoreError):
    """记录不存在（对应 HTTP 404）。"""


class TodoStore:
    """待办记录存储接口桩。

    数据目录通过构造参数 ``data_dir`` 指定，由启动参数传入；本阶段不读写磁盘。
    """

    def __init__(self, data_dir: Union[str, Path]) -> None:
        self.data_dir = Path(data_dir)

    # --- C1 ---------------------------------------------------------------
    def list_todos(self) -> List[Dict[str, Any]]:
        """返回当前全部待办记录（按创建顺序）。"""
        raise NotImplementedError("TodoStore.list_todos 尚未实现（T-02）")

    # --- C2 ---------------------------------------------------------------
    def add_todo(self, title: str) -> Dict[str, Any]:
        """新增待办记录；空白标题抛 ``ValidationError``。"""
        raise NotImplementedError("TodoStore.add_todo 尚未实现（T-02）")

    # --- C3 ---------------------------------------------------------------
    def update_title(self, todo_id: str, title: str) -> Dict[str, Any]:
        """更新指定记录标题；id 不存在抛 ``NotFoundError``。"""
        raise NotImplementedError("TodoStore.update_title 尚未实现（T-02）")

    # --- C4 ---------------------------------------------------------------
    def set_done(self, todo_id: str, done: bool) -> Dict[str, Any]:
        """设置指定记录完成状态；id 不存在抛 ``NotFoundError``。"""
        raise NotImplementedError("TodoStore.set_done 尚未实现（T-02）")

    # --- C5 ---------------------------------------------------------------
    def delete_todo(self, todo_id: str) -> bool:
        """删除指定记录；id 不存在抛 ``NotFoundError``。"""
        raise NotImplementedError("TodoStore.delete_todo 尚未实现（T-02）")


def create_store(data_dir: Optional[Union[str, Path]] = None) -> TodoStore:
    """按数据目录创建存储实例。

    ``data_dir`` 为空时使用当前工作目录下的 ``data`` 目录作为默认值；
    正式启动时应由启动参数显式指定。
    """
    if data_dir is None:
        data_dir = Path.cwd() / "data"
    return TodoStore(data_dir)
