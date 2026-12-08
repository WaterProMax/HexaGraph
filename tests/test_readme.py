"""README.md 运行说明的可执行校验。

仅使用标准库 pathlib 与 pytest。
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"


def _read_readme():
    """以 UTF-8 读取 README.md；文件缺失时明确失败而非中断收集。"""
    if not README.is_file():
        pytest.fail(f"README.md 缺失：期望文件存在于项目根目录 {README}")
    try:
        return README.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:  # pragma: no cover - 防御性分支
        pytest.fail(f"README.md 不是合法的 UTF-8 文本：{exc}")


def test_readme_file_exists():
    """README.md 必须存在于项目根目录。"""
    assert README.is_file(), f"README.md 缺失：期望文件存在于项目根目录 {README}"


def test_readme_is_utf8_non_empty():
    """README.md 必须以 UTF-8 可读且内容非空。"""
    text = _read_readme()
    assert text.strip(), "README.md 内容不能为空"


def test_readme_contains_pytest_command():
    """README.md 必须包含 pytest 运行命令说明。"""
    text = _read_readme()
    assert "pytest" in text, "README.md 缺少 pytest 运行命令说明"
    assert "python -m pytest" in text, "README.md 缺少 `python -m pytest` 运行命令说明"


def test_readme_mentions_test_index():
    """README.md 必须说明用例位于 tests/test_index.py。"""
    text = _read_readme()
    assert "tests/test_index.py" in text, "README.md 缺少 tests/test_index.py 的说明"