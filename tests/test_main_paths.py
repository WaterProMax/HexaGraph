"""主路径端到端测试：发布（F-01）、搜索（F-03）、标记已找回（F-05）。

仅使用 pytest 与标准库，通过临时 data_path 隔离数据。
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import services
import store


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def _make_valid_form() -> dict[str, Any]:
    """生成一个合法的发布表单。"""
    return {
        "title": "黑色钱包",
        "location": "图书馆三楼",
        "event_time": "2024-05-01 10:30",
        "description": "内有校园卡和少量现金",
        "contact": "13800000000",
        "type": "lost",
    }


def _make_items_for_search() -> list[dict[str, Any]]:
    """构造用于搜索测试的多条记录。"""
    return [
        {
            "id": "item1",
            "title": "黑色钱包",
            "description": "内有校园卡",
            "location": "图书馆三楼",
            "created_at": "2024-05-01T10:00:00+00:00",
            "status": "open",
        },
        {
            "id": "item2",
            "title": "Blue Umbrella",
            "description": "Found near the gate",
            "location": "Main Gate",
            "created_at": "2024-05-03T09:00:00+00:00",
            "status": "open",
        },
        {
            "id": "item3",
            "title": "学生证",
            "description": "姓名模糊，蓝色卡套",
            "location": "食堂二楼",
            "created_at": "2024-05-02T12:00:00+00:00",
            "status": "open",
        },
    ]


# ---------------------------------------------------------------------------
# F-01：发布路径 —— 校验通过后 add_item 写入文件
# ---------------------------------------------------------------------------

class TestPublishPath:
    """发布路径端到端测试（F-01）。"""

    @pytest.fixture()
    def data_path(self, tmp_path: Path) -> Path:
        return tmp_path / "data" / "items.json"

    def test_add_item_after_validation_writes_file_with_correct_fields(
        self, data_path: Path
    ) -> None:
        """校验通过后 add_item 写入文件，字段与输入一致。"""
        form = _make_valid_form()
        valid, errors = services.validate_form(form)
        assert valid is True
        assert errors == []

        record = store.add_item(form, data_path)

        # 字段与输入一致
        assert record["title"] == form["title"]
        assert record["location"] == form["location"]
        assert record["description"] == form["description"]
        assert record["contact"] == form["contact"]
        assert record["type"] == form["type"]

        # id 唯一且非空
        assert isinstance(record["id"], str) and len(record["id"]) > 0

        # status 为 open
        assert record["status"] == "open"

        # created_at 存在
        assert isinstance(record["created_at"], str) and len(record["created_at"]) > 0

        # 文件中确实有这条记录
        items = store.load_items(data_path)
        assert len(items) == 1
        assert items[0]["id"] == record["id"]

    def test_add_item_generates_unique_ids(self, data_path: Path) -> None:
        """多次 add_item 生成的 id 唯一。"""
        form = _make_valid_form()
        first = store.add_item(dict(form), data_path)
        second = store.add_item(dict(form), data_path)

        assert first["id"] != second["id"]

        items = store.load_items(data_path)
        assert len(items) == 2
        ids = {item["id"] for item in items}
        assert ids == {first["id"], second["id"]}

    def test_add_item_status_is_open(self, data_path: Path) -> None:
        """add_item 默认 status 为 open。"""
        form = _make_valid_form()
        record = store.add_item(form, data_path)
        assert record["status"] == "open"

        # 从文件读取也应该是 open
        items = store.load_items(data_path)
        assert items[0]["status"] == "open"

    def test_add_item_persists_to_file(self, data_path: Path) -> None:
        """add_item 后文件内容有效且包含新记录。"""
        form = _make_valid_form()
        store.add_item(form, data_path)

        assert data_path.exists()
        raw = json.loads(data_path.read_text(encoding="utf-8"))
        assert isinstance(raw, list)
        assert len(raw) == 1
        assert raw[0]["title"] == form["title"]


# ---------------------------------------------------------------------------
# F-03：搜索路径 —— 关键词检索
# ---------------------------------------------------------------------------

class TestSearchPath:
    """搜索路径端到端测试（F-03）。"""

    @pytest.fixture()
    def data_path(self, tmp_path: Path) -> Path:
        return tmp_path / "data" / "items.json"

    @pytest.fixture()
    def items_with_data(self, data_path: Path) -> list[dict[str, Any]]:
        """将预构造的记录写入数据文件并返回。"""
        items = _make_items_for_search()
        store.save_items(items, data_path)
        return items

    def test_search_matches_title_case_insensitive(
        self, data_path: Path, items_with_data: list[dict[str, Any]]
    ) -> None:
        """搜索命中标题，大小写不敏感。"""
        loaded = store.load_items(data_path)
        result = services.search_items(loaded, "blue")
        ids = [item["id"] for item in result]
        assert ids == ["item2"]

    def test_search_matches_description(
        self, data_path: Path, items_with_data: list[dict[str, Any]]
    ) -> None:
        """搜索命中描述。"""
        loaded = store.load_items(data_path)
        result = services.search_items(loaded, "校园卡")
        ids = [item["id"] for item in result]
        assert ids == ["item1"]

    def test_search_matches_location(
        self, data_path: Path, items_with_data: list[dict[str, Any]]
    ) -> None:
        """搜索命中地点。"""
        loaded = store.load_items(data_path)
        result = services.search_items(loaded, "食堂")
        ids = [item["id"] for item in result]
        assert ids == ["item3"]

    def test_search_multi_keyword_and(
        self, data_path: Path, items_with_data: list[dict[str, Any]]
    ) -> None:
        """多关键词 AND 匹配：两个关键词都需命中同一条目。"""
        loaded = store.load_items(data_path)

        # "BLUE gate" 应命中 item2（标题含 Blue，描述含 gate）
        result = services.search_items(loaded, "BLUE gate")
        ids = [item["id"] for item in result]
        assert ids == ["item2"]

        # "钱包 食堂" 分别在不同条目，不应命中任何
        result = services.search_items(loaded, "钱包 食堂")
        assert result == []

    def test_search_no_match_returns_empty(
        self, data_path: Path, items_with_data: list[dict[str, Any]]
    ) -> None:
        """无命中时返回空列表。"""
        loaded = store.load_items(data_path)
        result = services.search_items(loaded, "不存在的关键词xyz")
        assert result == []
        assert isinstance(result, list)

    def test_search_results_sorted_by_created_at_desc(
        self, data_path: Path, items_with_data: list[dict[str, Any]]
    ) -> None:
        """搜索结果按 created_at 倒序排列。"""
        loaded = store.load_items(data_path)

        # 空关键词返回全部，应按 created_at 倒序
        result = services.search_items(loaded, "")
        created = [item["created_at"] for item in result]
        assert created == sorted(created, reverse=True)
        # item2 (2024-05-03) > item3 (2024-05-02) > item1 (2024-05-01)
        ids = [item["id"] for item in result]
        assert ids == ["item2", "item3", "item1"]

    def test_search_empty_keyword_returns_all(
        self, data_path: Path, items_with_data: list[dict[str, Any]]
    ) -> None:
        """空关键词返回全部条目。"""
        loaded = store.load_items(data_path)

        assert len(services.search_items(loaded, "")) == 3
        assert len(services.search_items(loaded, "   ")) == 3
        assert len(services.search_items(loaded, None)) == 3


# ---------------------------------------------------------------------------
# F-05：标记已找回路径 —— 状态持久化与重启后仍为 found
# ---------------------------------------------------------------------------

class TestMarkFoundPath:
    """标记已找回路径端到端测试（F-05）。"""

    @pytest.fixture()
    def data_path(self, tmp_path: Path) -> Path:
        return tmp_path / "data" / "items.json"

    def test_mark_found_updates_status_in_get_item(self, data_path: Path) -> None:
        """mark_found 后 get_item 返回的状态为 found。"""
        record = store.add_item({"title": "雨伞", "type": "lost"}, data_path)
        item_id = record["id"]

        assert store.mark_found(item_id, data_path) is True

        found = store.get_item(item_id, data_path)
        assert found is not None
        assert found["status"] == "found"

    def test_mark_found_updates_status_in_load_items(self, data_path: Path) -> None:
        """mark_found 后 load_items 中该记录状态为 found。"""
        record = store.add_item({"title": "钥匙", "type": "lost"}, data_path)
        item_id = record["id"]

        store.mark_found(item_id, data_path)

        items = store.load_items(data_path)
        matched = [item for item in items if item["id"] == item_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "found"

    def test_mark_found_persists_after_reload(self, data_path: Path) -> None:
        """重新 load_items（模拟重启）后状态仍为 found。"""
        record = store.add_item({"title": "书包", "type": "lost"}, data_path)
        item_id = record["id"]

        store.mark_found(item_id, data_path)

        # 模拟重启：重新从文件加载
        reloaded_items = store.load_items(data_path)
        matched = [item for item in reloaded_items if item["id"] == item_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "found"

    def test_mark_found_missing_returns_false(self, data_path: Path) -> None:
        """标记不存在的记录返回 False。"""
        store.ensure_data_file(data_path)
        assert store.mark_found("nonexistent-id", data_path) is False

    def test_mark_found_file_content_reflects_found_status(
        self, data_path: Path
    ) -> None:
        """mark_found 后文件内容中 status 为 found。"""
        record = store.add_item({"title": "手表", "type": "lost"}, data_path)
        item_id = record["id"]

        store.mark_found(item_id, data_path)

        raw = json.loads(data_path.read_text(encoding="utf-8"))
        matched = [item for item in raw if item["id"] == item_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "found"


# ---------------------------------------------------------------------------
# 标准库导入断言：运行路径模块仅导入标准库
# ---------------------------------------------------------------------------

class TestStandardLibraryImports:
    """断言运行路径模块（store.py, services.py）仅导入标准库。"""

    STANDARD_LIBRARY_MODULES = {
        "json",
        "os",
        "tempfile",
        "uuid",
        "datetime",
        "pathlib",
        "typing",
        "re",
        "html",
        "urllib",
        "http",
        "ast",
        "sys",
        "io",
        "collections",
        "functools",
        "itertools",
        "operator",
        "string",
        "textwrap",
        "unicodedata",
        "enum",
        "abc",
        "contextlib",
        "copy",
        "pprint",
        "reprlib",
        "numbers",
        "math",
        "cmath",
        "decimal",
        "fractions",
        "random",
        "statistics",
        "hashlib",
        "hmac",
        "secrets",
        "time",
        "calendar",
        "zoneinfo",
        "logging",
        "warnings",
        "traceback",
        "inspect",
        "dis",
        "pickle",
        "shelve",
        "dbm",
        "sqlite3",
        "zlib",
        "gzip",
        "bz2",
        "lzma",
        "zipfile",
        "tarfile",
        "csv",
        "configparser",
        "tomllib",
        "argparse",
        "getopt",
        "gettext",
        "locale",
        "struct",
        "codecs",
        "unicodedata",
        "stringprep",
        "readline",
        "rlcompleter",
        "signal",
        "mmap",
        "ctypes",
        "threading",
        "multiprocessing",
        "concurrent",
        "subprocess",
        "sched",
        "queue",
        "socket",
        "ssl",
        "select",
        "selectors",
        "asyncio",
        "email",
        "mailbox",
        "mimetypes",
        "base64",
        "binascii",
        "quopri",
        "uu",
        "xml",
        "xmlrpc",
        "webbrowser",
        "cgi",
        "cgitb",
        "wsgiref",
        "ftplib",
        "poplib",
        "imaplib",
        "smtplib",
        "smtpd",
        "telnetlib",
        "socketserver",
        "http",
        "urllib",
        "xmlrpc",
        "ipaddress",
        "uuid",
        "socketserver",
        "http.server",
        "http.client",
        "http.cookies",
        "http.cookiejar",
        "unittest",
        "doctest",
        "test",
        "pdb",
        "profile",
        "timeit",
        "trace",
        "tracemalloc",
        "distutils",
        "importlib",
        "pkgutil",
        "modulefinder",
        "runpy",
        "site",
        "sysconfig",
        "platform",
        "errno",
        "stat",
        "posixpath",
        "ntpath",
        "genericpath",
        "fnmatch",
        "glob",
        "shutil",
        "filecmp",
        "fileinput",
        "linecache",
        "tokenize",
        "symbol",
        "token",
        "keyword",
        "tabnanny",
        "py_compile",
        "compileall",
        "pyclbr",
        "symtable",
        "code",
        "codeop",
        "compile",
        "__future__",
    }

    def _get_top_level_imports(self, module_path: Path) -> set[str]:
        """解析 Python 文件，提取顶层 import 的模块名。"""
        source = module_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(module_path))
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    # 取顶级模块名
                    top_level = alias.name.split(".")[0]
                    imports.add(top_level)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    top_level = node.module.split(".")[0]
                    imports.add(top_level)
        return imports

    def test_store_only_imports_standard_library(self) -> None:
        """store.py 仅导入标准库模块。"""
        store_path = Path(store.__file__)
        imports = self._get_top_level_imports(store_path)

        non_std = imports - self.STANDARD_LIBRARY_MODULES
        assert not non_std, (
            f"store.py 导入了非标准库模块: {non_std}"
        )

    def test_services_only_imports_standard_library(self) -> None:
        """services.py 仅导入标准库模块。"""
        services_path = Path(services.__file__)
        imports = self._get_top_level_imports(services_path)

        non_std = imports - self.STANDARD_LIBRARY_MODULES
        assert not non_std, (
            f"services.py 导入了非标准库模块: {non_std}"
        )


# ---------------------------------------------------------------------------
# HTTP 级断言（C3 渲染层）—— 若 app.py 不存在则跳过
# ---------------------------------------------------------------------------

def _app_module_available() -> bool:
    """检查 app 模块是否可用。"""
    spec = importlib.util.find_spec("app")
    return spec is not None


@pytest.mark.skipif(
    not _app_module_available(),
    reason="app.py 尚未产出（W3 未完成），跳过 HTTP 测试",
)
class TestHttpEndpoints:
    """HTTP 级断言：使用 http.server 启动服务并请求各端点。"""

    @pytest.fixture(scope="class")
    def server_setup(self, tmp_path_factory: pytest.TempPathFactory) -> Any:
        """在类级别启动 HTTP 服务器。"""
        import app  # noqa: F811

        data_dir = tmp_path_factory.mktemp("http_test_data")
        data_path = data_dir / "items.json"

        # 设置环境变量或修改 app 的数据路径
        original_data_path = getattr(app, "DATA_PATH", None)

        # 启动服务器
        from http.server import HTTPServer

        server = HTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        yield {
            "server": server,
            "base_url": base_url,
            "data_path": data_path,
            "original_data_path": original_data_path,
        }

        server.shutdown()

    def test_http_homepage_returns_200(self, server_setup: Any) -> None:
        """GET / 返回 200。"""
        import urllib.request

        url = f"{server_setup['base_url']}/"
        response = urllib.request.urlopen(url)
        assert response.status == 200

    def test_http_detail_page_returns_200_for_existing_item(
        self, server_setup: Any
    ) -> None:
        """GET /items/{id} 对存在的物品返回 200。"""
        import urllib.request

        # 先添加一个物品
        import store

        record = store.add_item(
            {"title": "测试物品", "type": "lost"}, server_setup["data_path"]
        )
        item_id = record["id"]

        url = f"{server_setup['base_url']}/items/{item_id}"
        response = urllib.request.urlopen(url)
        assert response.status == 200

    def test_http_detail_page_returns_404_for_missing_item(
        self, server_setup: Any
    ) -> None:
        """GET /items/{id} 对不存在的物品返回 404。"""
        import urllib.error
        import urllib.request

        url = f"{server_setup['base_url']}/items/nonexistent-id"
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(url)
        assert exc_info.value.code == 404

    def test_http_search_endpoint(self, server_setup: Any) -> None:
        """GET /search?q= 返回搜索结果。"""
        import urllib.request
        import urllib.parse

        # 先添加一些物品
        import store

        store.add_item(
            {"title": "黑色钱包", "description": "校园卡", "type": "lost"},
            server_setup["data_path"],
        )
        store.add_item(
            {"title": "Blue Umbrella", "description": "gate", "type": "found"},
            server_setup["data_path"],
        )

        query = urllib.parse.urlencode({"q": "钱包"})
        url = f"{server_setup['base_url']}/search?{query}"
        response = urllib.request.urlopen(url)
        assert response.status == 200
        html = response.read().decode("utf-8")
        assert "黑色钱包" in html

    def test_http_mark_found_endpoint(self, server_setup: Any) -> None:
        """POST /items/{id}/found 标记已找回。"""
        import urllib.request

        # 先添加一个物品
        import store

        record = store.add_item(
            {"title": "待找回物品", "type": "lost"}, server_setup["data_path"]
        )
        item_id = record["id"]

        url = f"{server_setup['base_url']}/items/{item_id}/found"
        req = urllib.request.Request(url, method="POST", data=b"")
        response = urllib.request.urlopen(req)
        # 可能重定向或直接返回
        assert response.status in (200, 302, 303)

        # 验证状态已更新
        updated = store.get_item(item_id, server_setup["data_path"])
        assert updated is not None
        assert updated["status"] == "found"
