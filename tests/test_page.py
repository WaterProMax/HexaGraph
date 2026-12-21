"""T-04 验收测试：页面与前端交互（src/page.js + server.js）。

覆盖：
  1. GET / 返回 HTTP 200 且 Content-Type 为 text/html
  2. 页面包含全部约定选择器：#title、#add、.item、.title、.state、.toggle、
     .edit、.delete、nav 内 3 个筛选按钮、.edit-input、.save-edit
  3. 页面默认「全部」筛选（all 按钮 aria-pressed=true 且带 active 类）
  4. 页面不使用 localStorage / sessionStorage / IndexedDB 作为数据源
  5. 所有读写走服务端 API（页面脚本只通过 /api/todos 与 /health 访问数据）
  6. 健康检查未通过时不呈现可操作状态（data-ready=false 且控件初始 disabled）
  7. 真实执行页面脚本（node + 最小 DOM 桩）：
     - /health 失败时控件保持 disabled、不请求 /api/todos
     - /health 通过后控件启用，动态生成的 .toggle/.edit/.delete 可点击
     - 健康检查通过但数据加载失败时回退为不可操作状态
     - 已完成记录 .state 文本为 done，未完成记录为 active
     - 空白标题被拒绝但页面保持可操作（返工缺陷回归）
  8. 真实服务进程：GET / 可访问，/api/todos 返回服务端持久化数据

所有测试均使用 tempfile 创建的独立临时数据目录，绝不写入仓库默认 data/todos.json。
"""

from __future__ import annotations

import json
import os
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


# ---------------------------------------------------------------------------
# 在 node 中真实执行页面脚本：最小 DOM 桩 + 可控 fetch
# ---------------------------------------------------------------------------

DOM_HARNESS = r"""
const page = require(PAGE_PATH);
const script = page.PAGE_SCRIPT;

function makeClassList(el) {
  return {
    toggle(name, force) {
      const set = new Set((el.className || '').split(/\s+/).filter(Boolean));
      if (force === undefined ? !set.has(name) : force) { set.add(name); } else { set.delete(name); }
      el.className = Array.from(set).join(' ');
    },
    contains(name) {
      return (el.className || '').split(/\s+/).filter(Boolean).includes(name);
    },
  };
}

function makeElement(tag) {
  const el = {
    tagName: String(tag).toUpperCase(),
    className: '',
    value: '',
    type: '',
    disabled: false,
    hidden: false,
    children: [],
    parentNode: null,
    attributes: {},
    listeners: {},
    setAttribute(name, value) { this.attributes[name] = String(value); },
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null; },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    dispatch(type, event) { (this.listeners[type] || []).forEach((fn) => fn(event || {})); },
  };
  el.classList = makeClassList(el);
  Object.defineProperty(el, 'textContent', {
    get() { return this._text === undefined ? '' : this._text; },
    set(v) { this._text = String(v); this.children = []; },
  });
  return el;
}

function walk(node, out) {
  out.push(node);
  (node.children || []).forEach((child) => walk(child, out));
  return out;
}

function buildDocument() {
  const app = makeElement('main');
  app.setAttribute('id', 'app');
  app.setAttribute('data-ready', 'false');

  const title = makeElement('input');
  title.setAttribute('id', 'title');
  title.setAttribute('data-action', 'title');
  title.disabled = true;

  const add = makeElement('button');
  add.setAttribute('id', 'add');
  add.setAttribute('data-action', 'add');
  add.disabled = true;

  const nav = makeElement('nav');
  const filters = ['all', 'active', 'done'].map((name) => {
    const btn = makeElement('button');
    btn.setAttribute('data-filter', name);
    btn.setAttribute('data-action', 'filter-' + name);
    btn.setAttribute('aria-pressed', name === 'all' ? 'true' : 'false');
    if (name === 'all') { btn.className = 'active'; }
    btn.disabled = true;
    nav.appendChild(btn);
    return btn;
  });

  const list = makeElement('ul');
  list.setAttribute('id', 'list');

  const empty = makeElement('p');
  empty.setAttribute('id', 'empty');
  empty.hidden = true;

  const status = makeElement('p');
  status.setAttribute('id', 'status');

  [title, add, nav, list, empty, status].forEach((el) => app.appendChild(el));

  const byId = { app, title, add, list, empty, status };
  const document = {
    readyState: 'complete',
    getElementById(id) { return byId[id] || null; },
    createElement(tag) { return makeElement(tag); },
    querySelectorAll(selector) {
      const all = walk(app, []);
      if (selector === '[data-action]') { return all.filter((el) => el.getAttribute('data-action') !== null); }
      if (selector === '[data-filter]') { return all.filter((el) => el.getAttribute('data-filter') !== null); }
      return [];
    },
    addEventListener() {},
  };
  return { document, app, title, add, list, status, filters };
}

function jsonResponse(status, payload) {
  return Promise.resolve({
    ok: status >= 200 && status < 300,
    status,
    text: () => Promise.resolve(JSON.stringify(payload)),
  });
}

// 等待页面脚本的 fetch promise 链全部结算（多轮微任务 + 宏任务）。
function settle() {
  return new Promise((resolve) => setTimeout(resolve, 0)).then(
    () => new Promise((resolve) => setTimeout(resolve, 0))
  );
}

function runScenario(fetchImpl) {
  const dom = buildDocument();
  const calls = [];
  const fetch = (url, options) => {
    calls.push({ url, method: (options && options.method) || 'GET' });
    return fetchImpl(url, options);
  };
  const fn = new Function('document', 'fetch', 'window', script);
  fn(dom.document, fetch, {});
  return settle().then(() => ({ dom, calls }));
}

function snapshot(dom) {
  const all = walk(dom.app, []);
  return {
    ready: dom.app.getAttribute('data-ready'),
    controls: all
      .filter((el) => el.getAttribute('data-action') !== null)
      .map((el) => ({ action: el.getAttribute('data-action'), disabled: el.disabled })),
    items: dom.list.children.map((item) => ({
      className: item.className,
      id: item.getAttribute('data-id'),
      classes: item.children.map((child) => child.className),
      texts: item.children.map((child) => child.textContent),
      disabled: item.children.map((child) => child.disabled),
    })),
    status: dom.status.textContent,
    statusState: dom.status.getAttribute('data-state'),
  };
}

function healthyFetch(url, options) {
  if (url === '/health') { return jsonResponse(200, { status: 'ok' }); }
  if (url === '/api/todos' && (!options || options.method === 'GET')) {
    return jsonResponse(200, {
      todos: [
        { id: 'a1', title: '买牛奶', done: false },
        { id: 'a2', title: '写周报', done: true },
      ],
    });
  }
  return jsonResponse(200, { todo: { id: 'a1', title: '买牛奶', done: true } });
}

async function main() {
  const results = {};

  // 场景 1：健康检查失败 -> 保持不可操作，且不请求 /api/todos
  const unhealthy = await runScenario((url) => {
    if (url === '/health') { return jsonResponse(503, { status: 'down' }); }
    return jsonResponse(200, { todos: [] });
  });
  results.unhealthy = snapshot(unhealthy.dom);
  results.unhealthyCalls = unhealthy.calls.map((c) => c.url);

  // 场景 2：健康检查通过 -> 启用控件并渲染记录
  const healthy = await runScenario(healthyFetch);
  results.healthy = snapshot(healthy.dom);
  results.healthyCalls = healthy.calls.map((c) => c.url + ' ' + c.method);

  // 场景 3：健康检查通过但列表加载失败 -> 回退为不可操作
  const loadFail = await runScenario((url) => {
    if (url === '/health') { return jsonResponse(200, { status: 'ok' }); }
    return jsonResponse(500, { error: '数据读取失败' });
  });
  results.loadFail = snapshot(loadFail.dom);

  // 场景 4：健康检查通过后点击动态 .toggle 按钮 -> 触发服务端 API
  const click = await runScenario(healthyFetch);
  const firstItem = click.dom.list.children[0];
  const toggleButton = firstItem.children.find((el) => el.className === 'toggle');
  toggleButton.dispatch('click', {});
  await settle();
  results.clickCalls = click.calls.map((c) => c.url + ' ' + c.method);

  // 场景 5：空白标题 -> 服务端 400 拒绝，但页面必须保持可操作
  const blank = await runScenario((url, options) => {
    if (url === '/health') { return jsonResponse(200, { status: 'ok' }); }
    if (url === '/api/todos' && options && options.method === 'POST') {
      return jsonResponse(400, { error: '标题不能为空' });
    }
    return jsonResponse(200, { todos: [{ id: 'a1', title: '买牛奶', done: false }] });
  });
  blank.dom.title.value = '   ';
  blank.dom.add.dispatch('click', {});
  await settle();
  results.blankTitle = snapshot(blank.dom);
  results.blankTitleCalls = blank.calls.map((c) => c.url + ' ' + c.method);

  // 场景 6：服务端拒绝非空标题（如 400）后页面仍可继续操作
  const rejected = await runScenario((url, options) => {
    if (url === '/health') { return jsonResponse(200, { status: 'ok' }); }
    if (url === '/api/todos' && options && options.method === 'POST') {
      return jsonResponse(400, { error: '标题不能为空' });
    }
    return jsonResponse(200, { todos: [{ id: 'a1', title: '买牛奶', done: false }] });
  });
  rejected.dom.title.value = '有效标题';
  rejected.dom.add.dispatch('click', {});
  await settle();
  results.rejected = snapshot(rejected.dom);

  process.stdout.write(JSON.stringify(results));
}

main().catch((err) => {
  process.stderr.write(String(err && err.stack ? err.stack : err));
  process.exitCode = 1;
});
"""


def run_dom_harness() -> dict:
    """在 node 中真实执行页面脚本并返回各场景快照。"""
    script = "const PAGE_PATH = " + json.dumps(str(PAGE_PATH)) + ";\n" + DOM_HARNESS
    return json.loads(run_node(script))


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
        nav = re.search(r"<nav\b.*?</nav>", self.html, re.DOTALL)
        self.assertIsNotNone(nav, "页面缺少 nav 筛选区")
        buttons = re.findall(r"<button\b[^>]*>", nav.group(0))
        self.assertEqual(len(buttons), 3, f"nav 内应有 3 个筛选按钮，实际：{buttons}")
        filters = re.findall(r'data-filter="([^"]+)"', nav.group(0))
        self.assertEqual(filters, ["all", "active", "done"])

    def test_default_filter_is_all(self) -> None:
        nav = re.search(r"<nav\b.*?</nav>", self.html, re.DOTALL)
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


class PageScriptBehaviourTest(unittest.TestCase):
    """真实执行页面脚本，验证健康检查与就绪状态行为。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.results = run_dom_harness()

    def test_health_failure_keeps_controls_disabled(self) -> None:
        snap = self.results["unhealthy"]
        self.assertEqual(snap["ready"], "false")
        self.assertTrue(snap["controls"], "页面应存在可操作控件")
        for control in snap["controls"]:
            with self.subTest(action=control["action"]):
                self.assertTrue(control["disabled"], f"{control['action']} 在健康检查失败时应禁用")
        self.assertEqual(snap["statusState"], "error")

    def test_health_failure_does_not_load_data(self) -> None:
        self.assertNotIn("/api/todos", self.results["unhealthyCalls"])

    def test_health_ok_enables_controls_and_renders_items(self) -> None:
        snap = self.results["healthy"]
        self.assertEqual(snap["ready"], "true")
        for control in snap["controls"]:
            with self.subTest(action=control["action"]):
                self.assertFalse(control["disabled"], f"{control['action']} 在就绪后应可用")
        self.assertEqual(len(snap["items"]), 2)
        item = snap["items"][0]
        self.assertEqual(item["className"], "item")
        self.assertEqual(item["id"], "a1")
        for required in ("title", "state", "toggle", "edit", "delete"):
            self.assertIn(required, item["classes"])
        self.assertIn("/api/todos GET", self.results["healthyCalls"])

    def test_state_text_matches_spec(self) -> None:
        """已完成记录 .state 文本为 done，未完成记录为 active。"""
        items = self.results["healthy"]["items"]
        by_id = {item["id"]: item for item in items}
        active_item = by_id["a1"]
        done_item = by_id["a2"]
        active_state = active_item["texts"][active_item["classes"].index("state")]
        done_state = done_item["texts"][done_item["classes"].index("state")]
        self.assertEqual(active_state, "active")
        self.assertEqual(done_state, "done")

    def test_load_failure_falls_back_to_not_ready(self) -> None:
        snap = self.results["loadFail"]
        self.assertEqual(snap["ready"], "false")
        for control in snap["controls"]:
            with self.subTest(action=control["action"]):
                self.assertTrue(control["disabled"])
        self.assertEqual(snap["statusState"], "error")

    def test_dynamic_toggle_calls_server_api(self) -> None:
        self.assertIn("/api/todos/a1/toggle POST", self.results["clickCalls"])

    def test_blank_title_keeps_page_operable(self) -> None:
        """返工回归：空白标题被拒绝后页面必须保持可操作。"""
        snap = self.results["blankTitle"]
        self.assertEqual(snap["ready"], "true", "空白标题不应把页面置为不可操作")
        for control in snap["controls"]:
            with self.subTest(action=control["action"]):
                self.assertFalse(control["disabled"], f"{control['action']} 应保持可用")
        self.assertEqual(snap["statusState"], "error")
        self.assertTrue(snap["status"], "空白标题应给出错误提示")
        # 客户端先行拒绝，不应发出 POST
        self.assertNotIn("/api/todos POST", self.results["blankTitleCalls"])

    def test_server_rejection_keeps_page_operable(self) -> None:
        """服务端 400 拒绝后页面仍可继续操作。"""
        snap = self.results["rejected"]
        self.assertEqual(snap["ready"], "true")
        for control in snap["controls"]:
            with self.subTest(action=control["action"]):
                self.assertFalse(control["disabled"], f"{control['action']} 应保持可用")
        self.assertEqual(snap["statusState"], "error")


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
                **dict(os.environ),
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
