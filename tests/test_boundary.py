"""F-06 / DEC-07 收敛口径的可执行边界检查。

以本测试文件所在目录的父目录为项目根目录，检查：
1. 根目录 .html 文件数量为 1；
2. 根目录不存在 .db/.sqlite/.sqlite3 数据库文件；
3. 根目录不存在测试文件与 pytest 配置之外的后端实现文件（.py 服务端脚本）。

仅依赖 pytest 与 Python 标准库（pathlib），不启动服务、不访问网络、不写外部状态。
"""

from pathlib import Path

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


def _root_files():
    """返回根目录下的普通文件（不递归）。"""
    assert ROOT.is_dir(), "项目根目录不存在: " + str(ROOT)
    return [p for p in ROOT.iterdir() if p.is_file()]


def _html_files():
    return sorted(p.name for p in _root_files() if p.suffix.lower() == ".html")


def _db_files():
    return sorted(p.name for p in _root_files() if p.suffix.lower() in DB_SUFFIXES)


def _backend_files():
    """根目录中既非测试文件、也非 pytest 配置的 .py 文件。"""
    offenders = []
    for p in _root_files():
        name = p.name
        if p.suffix.lower() != ".py":
            continue
        if name in ALLOWED_PY_NAMES:
            continue
        if name.startswith("test_") or name.endswith("_test.py"):
            continue
        offenders.append(name)
    return sorted(offenders)


def test_root_has_exactly_one_html_file():
    html_files = _html_files()
    assert len(html_files) == 1, (
        "根目录 .html 文件数量应为 1，实际为 "
        + str(len(html_files))
        + "，文件: "
        + ", ".join(html_files)
    )
    assert html_files[0] == "index.html", (
        "根目录唯一的 .html 文件应为 index.html，实际为: " + html_files[0]
    )


def test_root_has_no_database_files():
    db_files = _db_files()
    assert db_files == [], "根目录不应存在数据库文件，违规文件: " + ", ".join(db_files)


def test_root_has_no_backend_implementation_files():
    backend_files = _backend_files()
    assert backend_files == [], (
        "根目录不应存在测试文件与 pytest 配置之外的后端实现文件，违规文件: "
        + ", ".join(backend_files)
    )