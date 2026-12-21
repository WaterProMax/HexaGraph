"""应用骨架：解析启动参数并装配 M1 存储。

本阶段（脚手架）只负责：
- 定义启动参数 ``--data-dir``（数据目录由启动参数指定）；
- 依据参数创建 M1 存储实例（接口桩，见 ``src.store``）；
- 提供 ``create_app`` 装配入口，供后续 M2/M4 任务扩展。

不实现任何 HTTP 路由或持久化逻辑。
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import List, Optional, Sequence, Union

from src.store import TodoStore, create_store

__all__ = ["AppConfig", "build_parser", "parse_args", "create_app"]


class AppConfig:
    """应用配置：目前仅包含数据目录。"""

    def __init__(self, data_dir: Union[str, Path]) -> None:
        self.data_dir = Path(data_dir)

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return f"AppConfig(data_dir={str(self.data_dir)!r})"


def build_parser() -> argparse.ArgumentParser:
    """构造启动参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="todo-app",
        description="本机待办应用（脚手架阶段）",
    )
    parser.add_argument(
        "--data-dir",
        dest="data_dir",
        default=None,
        help="本机数据目录，用于保存待办记录；缺省为 ./data",
    )
    return parser


def parse_args(argv: Optional[Sequence[str]] = None) -> AppConfig:
    """解析启动参数并返回配置。"""
    parser = build_parser()
    namespace = parser.parse_args(list(argv) if argv is not None else None)
    data_dir = Path(namespace.data_dir) if namespace.data_dir else Path.cwd() / "data"
    return AppConfig(data_dir=data_dir)


def create_app(config: AppConfig) -> TodoStore:
    """装配应用：按配置的数据目录创建 M1 存储实例。

    返回存储实例；后续任务将在此基础上挂载 M2 接口与 M4 健康检查。
    """
    return create_store(config.data_dir)


def main(argv: Optional[List[str]] = None) -> int:
    """命令行入口（脚手架阶段仅打印装配结果）。"""
    config = parse_args(argv)
    store = create_app(config)
    print(f"data_dir={store.data_dir}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
