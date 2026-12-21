"""M4 健康检查实现（契约 C7）。

健康检查用于确认服务进程存活且数据目录可读写。检查结果以字典形式返回，
便于 HTTP 层直接序列化为 JSON：

- ``healthy``：布尔值，健康检查是否通过（契约 C7 的必需输出）；
- ``status``：``"ok"`` 表示健康，``"error"`` 表示异常；
- ``data_dir``：被检查的数据目录（字符串形式）；
- ``writable``：数据目录是否可写；
- ``detail``：异常时的说明信息（健康时为空字符串）。

``check_health`` 不抛异常：任何存储层/文件系统错误都会被转换为
``healthy=False`` / ``status="error"`` 的结果，保证健康检查接口本身始终可用。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from src.store import TodoStore

__all__ = ["check_health", "health_payload"]

HEALTHY = "ok"
UNHEALTHY = "error"


def _probe_writable(data_dir: Path) -> None:
    """确认数据目录存在且可写；失败时抛出 ``OSError``。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    probe = data_dir / ".health-probe"
    with open(probe, "w", encoding="utf-8") as handle:
        handle.write("ok")
    os.unlink(probe)


def check_health(store: TodoStore | str | Path) -> dict[str, Any]:
    """执行健康检查并返回结果字典。

    参数可以是 M1 存储实例，也可以是数据目录路径。检查内容：
    1. 数据目录可创建且可写；
    2. 存储层可正常读取记录（数据文件未损坏）。
    """
    if isinstance(store, TodoStore):
        data_dir = store.data_dir
        reader = store
    else:
        data_dir = Path(store)
        reader = TodoStore(data_dir)

    result: dict[str, Any] = {
        "healthy": False,
        "status": HEALTHY,
        "data_dir": str(data_dir),
        "writable": False,
        "detail": "",
    }
    try:
        _probe_writable(data_dir)
        result["writable"] = True
        reader.list_todos()
    except Exception as exc:  # noqa: BLE001 - 健康检查需吞掉所有异常
        result["status"] = UNHEALTHY
        result["detail"] = f"{type(exc).__name__}: {exc}"
    result["healthy"] = result["status"] == HEALTHY
    return result


def health_payload(store: TodoStore | str | Path) -> dict[str, Any]:
    """返回健康检查结果（``check_health`` 的别名，供 HTTP 层调用）。"""
    return check_health(store)
