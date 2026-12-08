"""index.html 内容校验测试。

仅使用标准库 pathlib 与 pytest。
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "index.html"

TITLE_KEYWORD = "Hello"
BODY_KEYWORD = "桌面复测通过"


def _read_index():
    """以 UTF-8 读取 index.html 原始内容；文件缺失时明确失败而非中断收集。"""
    if not INDEX.is_file():
        pytest.fail(f"index.html 缺失：期望文件存在于项目根目录 {INDEX}")
    try:
        return INDEX.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:  # pragma: no cover - 防御性分支
        pytest.fail(f"index.html 不是合法的 UTF-8 文本：{exc}")


def test_index_file_exists():
    """文件存在性：缺失时用例失败，而不是在收集阶段抛异常。"""
    assert INDEX.is_file(), f"index.html 缺失：期望文件存在于项目根目录 {INDEX}"


def test_index_is_utf8_non_empty():
    text = _read_index()
    assert text.strip(), "index.html 内容不能为空"


def test_title_contains_hello():
    """<title> 中必须包含 Hello。"""
    text = _read_index()
    match = re.search(r"<title>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    assert match, f"index.html 缺少 <title> 标签，未找到关键字：{TITLE_KEYWORD}"
    title = match.group(1)
    assert TITLE_KEYWORD in title, (
        f"<title> 中缺少关键字：{TITLE_KEYWORD}，实际标题内容：{title!r}"
    )


def test_body_contains_keyword():
    """正文中必须包含「桌面复测通过」。"""
    text = _read_index()
    assert BODY_KEYWORD in text, f"正文中缺少关键字：{BODY_KEYWORD}"