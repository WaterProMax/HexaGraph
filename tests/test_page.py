"""T-04 验收测试：页面与前端交互（src/page.js + server.js）。

覆盖：
  1. GET / 返回 HTTP 200 且 Content-Type 为 text/html
  2. 页面包含全部约定选择器：#title、#add、.item、.title、.state、.toggle、
     .edit、.delete、nav 内 3 个筛选按钮、.edit-input、.save-edit
  3. 页面默认「全部」筛选（all 按钮 aria-pressed=true 且带 active 类）
  4. 页面不使用 localStorage / sessionStorage / IndexedDB 作为数据源
  5. 所有读写走服务端 API（页面脚本只通过 /api/todos 与 /health 访问数据）
  6. 健康检查未通过时不呈现可操作状态（data-ready=false 且控件初始 disabled）
  7. 真实服务进程：GET / 可访问，/api/todos 返回服务端持久化数据

所有测试均使用 tempfile 创建的独立临时数据目录，绝不写入仓库默认 data/todos.json。
"""

from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_PATH = REPO_ROOT / "server.js"
PAGE_PATH = REPO_ROOT / "src" / "page.js"

# 约定选择器契约
REQUIRED_SELECTORS = [
    "#title",
    "#add",
    ".item",
    ".title",
    ".state",
    ".toggle",
    ".edit",
    ".delete",
    ".edit-input",
    ".save-edit",
]


def run_node(script: str) -> str:
    """在 node 中执行脚本并返回 stdout。"""
    completed = subprocess.run(
        ["node", "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"node 执行失败\nstdout={completed.stdout}\nstderr={completed.stderr}"
        )
    return completed.stdout


def render_page() -> str:
    """通过 node 真实调用 src/page.js 的 renderPage()。"""
    script = (
        "const page = require(" + json.dumps(str(PAGE_PATH)) + ");"
        "process.stdout.write(page.renderPage());"
    )
    return run_node(script)


def free_port() -> int:
    """获取一个空闲端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http_get(port: int, path: str) -> tuple[int, dict, str]:
    """发起一次真实 HTTP GET 请求。"""
    url = f"http://127.0.0.1:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=10) as res:
            body = res.read().decode("utf-8")
            return res.status, dict(res.headers), body
    except urllib.error.HTTPError as err:  # pragma: no cover - 非预期
        return err.code, dict(err.headers), err.read().decode("utf-8")


def wait_for_port(port: int, timeout: float = 15.0) -> None:
    """轮询等待端口可连接。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise AssertionError(f"等待端口 {port} 就绪超时")


class PageMarkupTest(unittest.TestCase):
    """静态页面契约（真实调用 renderPage）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.html = render_page()

    def test_returns_full_html_document(self) -> None:
        self.assertTrue(self.html.lstrip().lower().startswith("<!doctype html>"))
        self.assertIn("<html", self.html)
        self.assertIn("</html>", self.html)
        self.assertIn("<body", self.html)

    def test_contains_all_required_selectors(self) -> None:
        for selector in REQUIRED_SELECTORS:
            with self.subTest(selector=selector):
                if selector.startswith("#"):
                    pattern = r'id="' + re.escape(selector[1:]) + r'"'
                else:
                    pattern = r'class="[^"]*\b' + re.escape(selector[1:]) + r'\b[^"]*"'
                self.assertRegex(self.html, pattern, f"页面缺少选择器 {selector}")

    def test_nav_has_three_filter_buttons(self) -> None:
        nav = re.search(r"<nav\b.*?</nav>", self.html, re.S)
        self.assertIsNotNone(nav, "页面缺少 nav 筛选区")
        buttons = re.findall(r"<button\b[^>]*>", nav.group(0))
        self.assertEqual(len(buttons), 3, f"nav 内应有 3 个筛选按钮，实际：{buttons}")
        filters = re.findall(r'data-filter="([^"]+)"', nav.group(0))
        self.assertEqual(filters, ["all", "active", "done"])

    def test_default_filter_is_all(self) -> None:
        nav = re.search(r"<nav\b.*?</nav>", self.html, re.S)
        self.assertIsNotNone(nav)
        all_button = re.search(r"<button\b[^>]*data-filter=\"all\"[^>]*>", nav.group(0))
        self.assertIsNotNone(all_button)
        self.assertIn('aria-pressed="true"', all_button.group(0))
        self.assertIn("active", all_button.group(0))
        # 其余筛选按钮默认未选中
        for other in ("active", "done"):
            button = re.search(
                r"<button\b[^>]*data-filter=\"" + other + r"\"[^>]*>", nav.group(0)
            )
            self.assertIsNotNone(button)
            self.assertIn('aria-pressed="false"', button.group(0))

    def test_no_browser_storage_as_data_source(self) -> None:
        for forbidden in ("localStorage", "sessionStorage", "indexedDB"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, self.html)

    def test_reads_and_writes_go_through_server_api(self) -> None:
        self.assertIn("/api/todos", self.html)
        self.assertIn("/health", self.html)
        # 页面脚本必须使用 fetch 访问服务端
        self.assertIn("fetch(", self.html)

    def test_not_ready_state_hides_operable_controls(self) -> None:
        # 初始渲染即为不可操作状态，健康检查通过后才启用
        self.assertIn('data-ready="false"', self.html)
        self.assertIn("setReady(false)", self.html)
        self.assertIn("setReady(true)", self.html)
        self.assertIn("disabled", self.html)


class PageServerTest(unittest.TestCase):
    """真实启动 server.js 子进程，验证 GET / 与 API 路由。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="todo-page-"))
        self.data_dir = self.tmp / "data"
        self.port = free_port()
        self.child = subprocess.Popen(
            ["node", str(SERVER_PATH)],
            cwd=str(REPO_ROOT),
            env={
                **dict(__import__("os").environ),
                "HOST": "127.0.0.1",
                "PORT": str(self.port),
                "DATA_DIR": str(self.data_dir),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        wait_for_port(self.port)

    def tearDown(self) -> None:
        if self.child.poll() is None:
            self.child.kill()
        self.child.communicate(timeout=10)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_get_root_returns_html_page(self) -> None:
        status, headers, body = http_get(self.port, "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        for selector in REQUIRED_SELECTORS:
            with self.subTest(selector=selector):
                if selector.startswith("#"):
                    self.assertRegex(body, r'id="' + re.escape(selector[1:]) + r'"')
                else:
                    self.assertRegex(
                        body, r'class="[^"]*\b' + re.escape(selector[1:]) + r'\b[^"]*"'
                    )
        self.assertNotIn("localStorage", body)

    def test_health_ok(self) -> None:
        status, _, body = http_get(self.port, "/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_api_todos_reads_server_persisted_data(self) -> None:
        status, _, body = http_get(self.port, "/api/todos")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"todos": []})

        # 通过 API 写入后，数据文件真实落盘
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/todos",
            data=json.dumps({"title": "买牛奶"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as res:
            self.assertEqual(res.status, 201)
            created = json.loads(res.read().decode("utf-8"))["todo"]
        self.assertEqual(created["title"], "买牛奶")

        persisted = json.loads((self.data_dir / "todos.json").read_text(encoding="utf-8"))
        self.assertEqual([t["title"] for t in persisted], ["买牛奶"])

        status, _, body = http_get(self.port, "/api/todos")
        self.assertEqual(status, 200)
        self.assertEqual([t["id"] for t in json.loads(body)["todos"]], [created["id"]])


if __name__ == "__main__":
    unittest.main()
