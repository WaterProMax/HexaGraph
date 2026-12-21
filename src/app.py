"""应用装配与 M2 接口实现。

本模块在脚手架基础上补齐：

- M2 查询/增删改接口（契约 C6）：以 ``TodoApi`` 暴露，方法返回
  ``(status_code, payload)`` 二元组，便于 HTTP 层直接使用；
- M4 健康检查（契约 C7）：委托 ``src.health.check_health``；
- 启动参数 ``--data-dir`` 指定数据目录，``create_app`` 装配存储与接口。

错误映射：
- 空白标题等输入错误 -> 400；
- 记录不存在 -> 404；
- 存储层其它错误 -> 500。

``TodoApi`` 不依赖具体 Web 框架，路由表 ``ROUTES`` 描述 HTTP 方法、路径与
处理函数的对应关系，``dispatch`` 按路由表分发请求，便于测试与后续接入。
"""

from __future__ import annotations

import argparse
import inspect
import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from src.health import check_health
from src.store import (
    NotFoundError,
    StoreError,
    TodoStore,
    ValidationError,
    create_store,
)

__all__ = [
    "ROUTES",
    "App",
    "AppConfig",
    "TodoApi",
    "build_parser",
    "create_app",
    "main",
    "parse_args",
]

StatusPayload = tuple[int, dict[str, Any]]


class AppConfig:
    """应用配置：目前仅包含数据目录。"""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return f"AppConfig(data_dir={str(self.data_dir)!r})"


def build_parser() -> argparse.ArgumentParser:
    """构造启动参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="todo-app",
        description="本机待办应用",
    )
    parser.add_argument(
        "--data-dir",
        dest="data_dir",
        default=None,
        help="本机数据目录，用于保存待办记录；缺省为 ./data",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> AppConfig:
    """解析启动参数并返回配置。"""
    parser = build_parser()
    namespace = parser.parse_args(list(argv) if argv is not None else None)
    data_dir = Path(namespace.data_dir) if namespace.data_dir else Path.cwd() / "data"
    return AppConfig(data_dir=data_dir)


def _error(status: int, message: str) -> StatusPayload:
    return status, {"error": message}


class TodoApi:
    """M2 接口实现：查询/新增/改标题/切换完成/删除 + 健康检查。

    所有方法返回 ``(status_code, payload)``，不抛异常。
    """

    def __init__(self, store: TodoStore) -> None:
        self.store = store

    # --- C6 查询 ----------------------------------------------------------
    def list_todos(self) -> StatusPayload:
        try:
            return 200, {"todos": self.store.list_todos()}
        except StoreError as exc:
            return _error(500, str(exc))

    # --- C6 新增 ----------------------------------------------------------
    def add_todo(self, body: dict[str, Any] | None = None) -> StatusPayload:
        title = self._title_from(body)
        try:
            todo = self.store.add_todo(title)
        except ValidationError as exc:
            return _error(400, str(exc))
        except StoreError as exc:
            return _error(500, str(exc))
        return 201, {"todo": todo}

    # --- C6 改标题 --------------------------------------------------------
    def update_title(
        self, todo_id: str, body: dict[str, Any] | None = None
    ) -> StatusPayload:
        title = self._title_from(body)
        try:
            todo = self.store.update_title(todo_id, title)
        except ValidationError as exc:
            return _error(400, str(exc))
        except NotFoundError as exc:
            return _error(404, str(exc))
        except StoreError as exc:
            return _error(500, str(exc))
        return 200, {"todo": todo}

    # --- C6 切换完成 ------------------------------------------------------
    def set_done(
        self, todo_id: str, body: dict[str, Any] | None = None
    ) -> StatusPayload:
        if not isinstance(body, dict) or "done" not in body:
            return _error(400, "缺少 done 字段")
        done = body["done"]
        if not isinstance(done, bool):
            return _error(400, "done 必须是布尔值")
        try:
            todo = self.store.set_done(todo_id, done)
        except NotFoundError as exc:
            return _error(404, str(exc))
        except StoreError as exc:
            return _error(500, str(exc))
        return 200, {"todo": todo}

    # --- C6 删除 ----------------------------------------------------------
    def delete_todo(self, todo_id: str) -> StatusPayload:
        try:
            self.store.delete_todo(todo_id)
        except NotFoundError as exc:
            return _error(404, str(exc))
        except StoreError as exc:
            return _error(500, str(exc))
        return 200, {"deleted": todo_id}

    # --- C7 健康检查 ------------------------------------------------------
    def health(self) -> StatusPayload:
        result = check_health(self.store)
        return (200 if result["status"] == "ok" else 503), result

    # --- 辅助 -------------------------------------------------------------
    @staticmethod
    def _title_from(body: dict[str, Any] | None) -> Any:
        """从请求体取 title；缺失时返回 ``None`` 交由存储层判为 400。"""
        if not isinstance(body, dict):
            return None
        return body.get("title")


# 路由表：(HTTP 方法, 路径正则, 处理函数名)
ROUTES: list[tuple[str, re.Pattern[str], str]] = [
    ("GET", re.compile(r"^/health$"), "health"),
    ("GET", re.compile(r"^/todos$"), "list_todos"),
    ("POST", re.compile(r"^/todos$"), "add_todo"),
    ("PUT", re.compile(r"^/todos/(?P<id>[^/]+)$"), "update_title"),
    ("PATCH", re.compile(r"^/todos/(?P<id>[^/]+)$"), "set_done"),
    ("DELETE", re.compile(r"^/todos/(?P<id>[^/]+)$"), "delete_todo"),
]


class App:
    """应用对象：持有存储与接口，并提供按路由表分发的 ``dispatch``。"""

    def __init__(self, store: TodoStore) -> None:
        self.store = store
        self.api = TodoApi(store)

    def dispatch(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> StatusPayload:
        """按路由表分发请求，返回 ``(status_code, payload)``。"""
        method = method.upper()
        for route_method, pattern, handler_name in ROUTES:
            match = pattern.match(path)
            if not match or route_method != method:
                continue
            handler: Callable[..., StatusPayload] = getattr(self.api, handler_name)
            params = inspect.signature(handler).parameters
            args: list[Any] = []
            if "todo_id" in params:
                args.append(match.group("id"))
            if "body" in params:
                args.append(body)
            return handler(*args)
        return _error(404, f"未找到路由: {method} {path}")

    def handle_json(self, method: str, path: str, raw_body: str = "") -> tuple[int, str]:
        """接收原始 JSON 请求体并返回 ``(status_code, json_text)``。"""
        body: dict[str, Any] | None = None
        if raw_body and raw_body.strip():
            try:
                parsed = json.loads(raw_body)
            except json.JSONDecodeError:
                status, payload = _error(400, "请求体不是合法 JSON")
                return status, json.dumps(payload, ensure_ascii=False)
            if not isinstance(parsed, dict):
                status, payload = _error(400, "请求体必须是 JSON 对象")
                return status, json.dumps(payload, ensure_ascii=False)
            body = parsed
        status, payload = self.dispatch(method, path, body)
        return status, json.dumps(payload, ensure_ascii=False)


def create_app(config: AppConfig) -> App:
    """装配应用：按配置的数据目录创建 M1 存储并挂载 M2/M4 接口。"""
    store = create_store(config.data_dir)
    return App(store)


def main(argv: list[str] | None = None) -> int:
    """命令行入口：解析参数并装配应用。"""
    config = parse_args(argv)
    app = create_app(config)
    print(f"data_dir={app.store.data_dir}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
