import ast
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from greet import greet

# 标准库白名单 + 本项目模块（pytest 作为测试工具允许）
ALLOWED_TOP_LEVEL_MODULES = {"sys", "os", "ast", "io", "contextlib", "greet", "pytest"}

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_FILE = os.path.join(PROJECT_ROOT, "src", "greet.py")
TEST_FILE = os.path.join(PROJECT_ROOT, "tests", "test_greet.py")

MAX_SRC_LINES = 20


def test_greet_is_importable():
    """导入自检：greet 可被导入且为可调用对象。"""
    assert callable(greet)


def test_greet_alice(capsys):
    greet("Alice")
    captured = capsys.readouterr()
    assert captured.out == "Hello, Alice!\n"


def test_greet_empty(capsys):
    """F-01：greet("") 的标准输出为 "Hello, !\\n"。"""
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
    """F-04：src/greet.py 与 tests/test_greet.py 的 import 仅来自标准库白名单或本项目模块。"""
    for path in (SRC_FILE, TEST_FILE):
        assert os.path.isfile(path), f"缺少文件: {path}"
        modules = _top_level_imports(path)
        unexpected = modules - ALLOWED_TOP_LEVEL_MODULES
        assert not unexpected, f"{path} 引入了非白名单模块: {sorted(unexpected)}"


def test_import_checker_detects_third_party(tmp_path):
    """自检：依赖检查逻辑本身不是恒真——能识别出第三方 import。"""
    sample = tmp_path / "sample.py"
    sample.write_text("import requests\nfrom numpy import array\n", encoding="utf-8")
    modules = _top_level_imports(str(sample))
    assert modules == {"requests", "numpy"}
    assert modules - ALLOWED_TOP_LEVEL_MODULES


def test_src_file_length_within_limit():
    """N-04：src/greet.py 行数不超过约 20 行。"""
    with open(SRC_FILE, "r", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    assert len(lines) <= MAX_SRC_LINES, f"src/greet.py 有 {len(lines)} 行，超过 {MAX_SRC_LINES} 行"


def test_greet_has_docstring():
    """N-04：greet 函数带简短 docstring。"""
    assert greet.__doc__ is not None
    assert greet.__doc__.strip(), "greet 的 docstring 不能为空"


def test_src_has_no_mutable_module_level_state():
    """范围检查：src/greet.py 无模块级可变全局状态（list/dict/set 字面量或调用）。"""
    with open(SRC_FILE, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=SRC_FILE)

    mutable_literals = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)
    offenders = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            value = node.value
        else:
            continue
        if isinstance(value, mutable_literals):
            offenders.append(ast.dump(value)[:60])
        elif isinstance(value, ast.Call):
            offenders.append(ast.dump(value)[:60])
    assert not offenders, f"src/greet.py 存在模块级可变全局状态: {offenders}"