import ast
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from greet import greet

# 标准库白名单 + 本项目模块
ALLOWED_TOP_LEVEL_MODULES = {"sys", "os", "ast", "io", "contextlib", "greet"}

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_FILE = os.path.join(PROJECT_ROOT, "src", "greet.py")
TEST_FILE = os.path.join(PROJECT_ROOT, "tests", "test_greet.py")


def test_greet_is_importable():
    """导入自检：greet 可被导入且为可调用对象。"""
    assert callable(greet)


def test_greet_alice(capsys):
    greet("Alice")
    captured = capsys.readouterr()
    assert captured.out == "Hello, Alice!\n"


def test_greet_empty(capsys):
    greet("")
    captured = capsys.readouterr()
    assert captured.out == "Hello, !\n"


def _top_level_imports(path):
    """返回文件中所有 import 语句的顶层模块名集合。"""
    with open(path, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=path)

    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            # 相对导入（level > 0）属于本项目内部模块
            if node.level and node.level > 0:
                continue
            if node.module:
                modules.add(node.module.split(".")[0])
    return modules


def test_no_third_party_runtime_dependencies():
    """依赖检查：src/greet.py 与 tests/test_greet.py 的 import 仅来自标准库白名单或本项目模块。"""
    for path in (SRC_FILE, TEST_FILE):
        assert os.path.isfile(path), f"缺少文件: {path}"
        modules = _top_level_imports(path)
        unexpected = modules - ALLOWED_TOP_LEVEL_MODULES
        assert not unexpected, f"{path} 引入了非白名单模块: {sorted(unexpected)}"