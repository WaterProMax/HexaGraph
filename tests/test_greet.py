import ast
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from greet import greet

# 本项目模块（src 下的模块名）；标准库通过 sys.stdlib_module_names 判定，
# pytest 作为测试工具允许。
PROJECT_MODULES = {"greet"}
TEST_TOOL_MODULES = {"pytest"}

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


def _is_allowed_module(name):
    """标准库、本项目模块或测试工具（pytest）视为允许。"""
    return name in sys.stdlib_module_names or name in PROJECT_MODULES or name in TEST_TOOL_MODULES


def test_no_third_party_runtime_dependencies():
    """F-04：src/greet.py 与 tests/test_greet.py 的 import 仅来自标准库或本项目模块。"""
    for path in (SRC_FILE, TEST_FILE):
        assert os.path.isfile(path), f"缺少文件: {path}"
        modules = _top_level_imports(path)
        unexpected = {m for m in modules if not _is_allowed_module(m)}
        assert not unexpected, f"{path} 引入了非标准库/非本项目模块: {sorted(unexpected)}"


def test_import_checker_detects_third_party(tmp_path):
    """自检：依赖检查逻辑本身不是恒真——能识别出第三方 import。"""
    sample = tmp_path / "sample.py"
    sample.write_text("import requests\nfrom numpy import array\n", encoding="utf-8")
    modules = _top_level_imports(str(sample))
    assert {"requests", "numpy"} <= modules
    assert not _is_allowed_module("requests")
    assert not _is_allowed_module("numpy")


def test_import_checker_accepts_stdlib(tmp_path):
    """自检：标准库（如 pathlib）不会被误判为第三方。"""
    sample = tmp_path / "sample_stdlib.py"
    sample.write_text("import pathlib\nfrom collections import OrderedDict\n", encoding="utf-8")
    modules = _top_level_imports(str(sample))
    assert {"pathlib", "collections"} <= modules
    assert all(_is_allowed_module(m) for m in modules)


def test_src_file_length_within_limit():
    """N-04：src/greet.py 行数不超过约 20 行。"""
    with open(SRC_FILE, "r", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    assert len(lines) <= MAX_SRC_LINES, f"src/greet.py 有 {len(lines)} 行，超过 {MAX_SRC_LINES} 行"


def test_greet_has_docstring():
    """N-04：greet 函数带简短 docstring。"""
    assert greet.__doc__ is not None
    assert greet.__doc__.strip(), "greet 的 docstring 不能为空"


_MUTABLE_LITERALS = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)
_MUTABLE_CONSTRUCTORS = {"list", "dict", "set", "bytearray", "defaultdict", "deque"}


def _is_mutable_value(value):
    """判断赋值右侧是否为可变对象构造（字面量/推导式/明确的可变构造调用）。"""
    if isinstance(value, _MUTABLE_LITERALS):
        return True
    if isinstance(value, ast.Call):
        func = value.func
        if isinstance(func, ast.Name) and func.id in _MUTABLE_CONSTRUCTORS:
            return True
        if isinstance(func, ast.Attribute) and func.attr in _MUTABLE_CONSTRUCTORS:
            return True
    return False


def _mutable_module_level_assignments(tree):
    """返回模块级可变全局赋值的描述列表。"""
    offenders = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            value = node.value
        else:
            continue
        if _is_mutable_value(value):
            offenders.append(ast.dump(value)[:60])
    return offenders


def test_src_has_no_mutable_module_level_state():
    """范围检查：src/greet.py 无模块级可变全局状态（list/dict/set 字面量或可变构造调用）。"""
    with open(SRC_FILE, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=SRC_FILE)

    offenders = _mutable_module_level_assignments(tree)
    assert not offenders, f"src/greet.py 存在模块级可变全局状态: {offenders}"


def test_mutable_state_checker_ignores_immutable_calls():
    """自检：不可变调用赋值（如 os.path.join(...)）不应被误判为可变全局状态。"""
    tree = ast.parse(
        "import os\n"
        "BASE = os.path.join('a', 'b')\n"
        "NAME = str(1)\n"
        "COUNT = 3\n",
        filename="<sample>",
    )
    assert _mutable_module_level_assignments(tree) == []


def test_mutable_state_checker_detects_mutable_literals():
    """自检：list/dict/set 字面量与可变构造调用应被识别。"""
    tree = ast.parse(
        "ITEMS = []\n"
        "MAPPING = {}\n"
        "NAMES = set()\n"
        "PAIRS = [(1, 2)]\n",
        filename="<sample>",
    )
    assert len(_mutable_module_level_assignments(tree)) == 4