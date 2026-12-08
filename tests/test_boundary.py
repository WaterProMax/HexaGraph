"""F-06 / DEC-07 收敛口径的可执行边界检查。

以本测试文件所在目录的父目录为项目根目录，检查：
1. 根目录 .html 文件数量为 1；
2. 根目录不存在 .db/.sqlite/.sqlite3 数据库文件；
3. 根目录不存在测试文件与 pytest 配置之外的后端实现文件（.py 服务端脚本）。

除真实根目录检查外，还用临时目录构造违规场景，验证检查逻辑本身
确实会失败并指出违规文件名（保证边界检查不是形式通过）。

仅依赖 pytest 与 Python 标准库（tempfile、pathlib），不启动服务、
不访问网络、不写仓库内外部状态。
"""

import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

DB_SUFFIXES = {".db", ".sqlite", ".sqlite3"}

# 允许出现在根目录的 .py 文件：测试文件与 pytest 配置
ALLOWED_PY_NAMES = {
    "conftest.py",
    "pytest.ini",
    "pyproject.toml",
    "setup.cfg",
    "tox.ini",
}


# ---------------------------------------------------------------------------
# 可复用的检查逻辑（对任意目录生效，便于用临时目录验证失败可感知）
# ---------------------------------------------------------------------------


def _root_files(root_dir):
    """返回目录下的普通文件（不递归）。"""
    root = Path(root_dir)
    assert root.is_dir(), "项目根目录不存在: " + str(root)
    return [p for p in root.iterdir() if p.is_file()]


def _html_files(root_dir):
    return sorted(p.name for p in _root_files(root_dir) if p.suffix.lower() == ".html")


def _db_files(root_dir):
    return sorted(
        p.name for p in _root_files(root_dir) if p.suffix.lower() in DB_SUFFIXES
    )


def _backend_files(root_dir):
    """目录中既非测试文件、也非 pytest 配置的 .py 文件。"""
    offenders = []
    for p in _root_files(root_dir):
        name = p.name
        if p.suffix.lower() != ".py":
            continue
        if name in ALLOWED_PY_NAMES:
            continue
        if name.startswith("test_") or name.endswith("_test.py"):
            continue
        offenders.append(name)
    return sorted(offenders)


def check_single_html(root_dir):
    """断言目录内恰好一个 .html 且为 index.html，失败信息含违规文件名。"""
    html_files = _html_files(root_dir)
    assert len(html_files) == 1, (
        "根目录 .html 文件数量应为 1，实际为 "
        + str(len(html_files))
        + "，文件: "
        + ", ".join(html_files)
    )
    assert html_files[0] == "index.html", (
        "根目录唯一的 .html 文件应为 index.html，实际为: " + html_files[0]
    )


def check_no_database(root_dir):
    """断言目录内无数据库文件，失败信息含违规文件名。"""
    db_files = _db_files(root_dir)
    assert db_files == [], "根目录不应存在数据库文件，违规文件: " + ", ".join(db_files)


def check_no_backend(root_dir):
    """断言目录内无后端实现文件，失败信息含违规文件名。"""
    backend_files = _backend_files(root_dir)
    assert backend_files == [], (
        "根目录不应存在测试文件与 pytest 配置之外的后端实现文件，违规文件: "
        + ", ".join(backend_files)
    )


# ---------------------------------------------------------------------------
# 真实项目根目录：正常场景必须通过
# ---------------------------------------------------------------------------


def test_root_has_exactly_one_html_file():
    check_single_html(ROOT)


def test_root_has_no_database_files():
    check_no_database(ROOT)


def test_root_has_no_backend_implementation_files():
    check_no_backend(ROOT)


# ---------------------------------------------------------------------------
# 临时目录：违规场景必须失败，且失败信息指出违规文件名
# ---------------------------------------------------------------------------


@pytest.fixture()
def tmp_root(tmp_path):
    """提供一个干净的临时根目录，内含合法 index.html。"""
    (tmp_path / "index.html").write_text("<html><body>Hello</body></html>", "utf-8")
    return tmp_path


def test_clean_tmp_dir_passes_all_checks(tmp_root):
    """对照用例：干净目录下三项检查均通过，证明违规用例的失败来自违规文件。"""
    check_single_html(tmp_root)
    check_no_database(tmp_root)
    check_no_backend(tmp_root)


def test_multiple_html_files_fail_with_names(tmp_root):
    (tmp_root / "extra.html").write_text("<html></html>", "utf-8")
    with pytest.raises(AssertionError) as excinfo:
        check_single_html(tmp_root)
    message = str(excinfo.value)
    assert "extra.html" in message, "失败信息应指出违规文件 extra.html，实际: " + message
    assert "index.html" in message, "失败信息应列出全部 .html 文件，实际: " + message


def test_single_html_not_index_fails_with_name(tmp_path):
    (tmp_path / "main.html").write_text("<html></html>", "utf-8")
    with pytest.raises(AssertionError) as excinfo:
        check_single_html(tmp_path)
    message = str(excinfo.value)
    assert "main.html" in message, "失败信息应指出违规文件 main.html，实际: " + message


@pytest.mark.parametrize("db_name", ["app.db", "data.sqlite", "cache.sqlite3"])
def test_database_file_fails_with_name(tmp_root, db_name):
    (tmp_root / db_name).write_text("", "utf-8")
    with pytest.raises(AssertionError) as excinfo:
        check_no_database(tmp_root)
    message = str(excinfo.value)
    assert db_name in message, "失败信息应指出违规文件 " + db_name + "，实际: " + message


def test_multiple_database_files_all_reported(tmp_root):
    for name in ("a.db", "b.sqlite", "c.sqlite3"):
        (tmp_root / name).write_text("", "utf-8")
    with pytest.raises(AssertionError) as excinfo:
        check_no_database(tmp_root)
    message = str(excinfo.value)
    for name in ("a.db", "b.sqlite", "c.sqlite3"):
        assert name in message, "失败信息应指出违规文件 " + name + "，实际: " + message


def test_backend_py_file_fails_with_name(tmp_root):
    (tmp_root / "server.py").write_text("print('hi')\n", "utf-8")
    with pytest.raises(AssertionError) as excinfo:
        check_no_backend(tmp_root)
    message = str(excinfo.value)
    assert "server.py" in message, "失败信息应指出违规文件 server.py，实际: " + message


def test_multiple_backend_py_files_all_reported(tmp_root):
    for name in ("app.py", "api.py"):
        (tmp_root / name).write_text("", "utf-8")
    with pytest.raises(AssertionError) as excinfo:
        check_no_backend(tmp_root)
    message = str(excinfo.value)
    for name in ("app.py", "api.py"):
        assert name in message, "失败信息应指出违规文件 " + name + "，实际: " + message


def test_allowed_py_files_do_not_trigger_backend_check(tmp_root):
    """conftest.py 与 test_*.py 属于测试文件，不应被判为后端实现文件。"""
    (tmp_root / "conftest.py").write_text("", "utf-8")
    (tmp_root / "test_sample.py").write_text("", "utf-8")
    check_no_backend(tmp_root)


def test_temp_dir_checks_do_not_touch_repo_state():
    """临时目录检查不依赖也不修改仓库根目录内容。"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "index.html").write_text("<html></html>", "utf-8")
        check_single_html(tmp_path)
        check_no_database(tmp_path)
        check_no_backend(tmp_path)
    # 仓库根目录仍满足边界
    check_single_html(ROOT)
    check_no_database(ROOT)
    check_no_backend(ROOT)