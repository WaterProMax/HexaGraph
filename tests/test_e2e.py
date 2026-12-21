"""T-05 端到端验收测试（F1–F6、NF1、NF2）。

端到端链路（真实 HTTP）：

    页面控件 -> 真实页面脚本 ``src/static/app.js`` -> 真实 HTTP 请求
    -> 真实 HTTP 服务端（``src.app.App`` 的路由表 + ``handle_json`` 序列化层）
    -> M1 持久化存储 -> 数据目录中的 ``todos.json``

测试方式：
- 用 ``http.server`` 起一个真实 HTTP 服务，请求体/响应体都走 JSON 编解码，
  路由与状态码由 ``App.dispatch`` / ``App.handle_json`` 决定；
- 在 Node 中加载真实页面脚本，用最小 DOM 渲染 ``src/templates/index.html``
  中的真实控件，页面脚本使用真实 ``fetch`` 访问上面的 HTTP 服务；
- 所有断言基于页面可见结果（列表项标题、完成状态、计数文本、控件 disabled
  与 aria-pressed 状态）以及数据目录中的真实持久化文件。

覆盖：
- F1 添加（含空白标题不保存）
- F2 编辑标题（只改目标记录）
- F3 切换完成状态与“全部/未完成/已完成”筛选及计数
- F4 删除（列表与持久化数据中都不存在）
- F5 刷新恢复（新建页面实例从服务端恢复）
- F6 同数据目录重启后新上下文读取（丢弃旧服务与旧页面，重新装配）
- NF1 稳定性：可重复启动、健康检查通过后才允许交互
- NF2 可观测断言：断言基于页面控件与可见结果，不以源码自报代替
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self

import pytest

from src.app import App, AppConfig, create_app

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "src" / "static" / "app.js"
INDEX_HTML = ROOT / "src" / "templates" / "index.html"

NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="需要 node 运行页面脚本")


# --- 真实 HTTP 服务 ------------------------------------------------------
class _Handler(BaseHTTPRequestHandler):
    """把 HTTP 请求交给真实应用（路由 + JSON 序列化），返回真实状态码与 JSON。"""

    protocol_version = "HTTP/1.1"
    app: App  # 由 HttpServer 注入

    def _read_body(self) -> str:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return ""
        return self.rfile.read(length).decode("utf-8")

    def _respond(self, method: str) -> None:
        raw_body = self._read_body()
        status, text = self.app.handle_json(method, self.path, raw_body)
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - http.server 约定
        self._respond("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._respond("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._respond("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._respond("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._respond("DELETE")

    def log_message(self, *args: Any) -> None:  # pragma: no cover - 静默日志
        pass


class HttpServer:
    """在后台线程中运行真实 HTTP 服务，暴露 base_url。"""

    def __init__(self, app: App) -> None:
        handler = type("BoundHandler", (_Handler,), {"app": app})
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=10)


# --- 页面驱动脚本 --------------------------------------------------------
# 在 Node 中执行：构造最小 DOM、加载真实 app.js、用真实 fetch 访问真实 HTTP 服务，
# 按场景驱动真实页面控件并输出页面可见状态。
#
# 场景：
# - full：完整交互流程（添加/空白/切换/筛选/编辑/删除/刷新恢复）
# - toggle：添加两条并切换首条完成状态后立即快照结束（不再编辑/删除）
# - reload：仅加载页面并快照（用于重启后新上下文读取）
# - errors：直接对真实 HTTP 接口发起非法请求，记录状态码与响应体
DRIVER = r"""
const fs = require('fs');
const path = require('path');

const appJsPath = process.argv[2];
const htmlPath = process.argv[3];
const scenario = process.argv[4] || 'full';
const baseUrl = process.argv[5] || '';

// --- 最小 DOM 实现 ------------------------------------------------------
class ClassList {
  constructor(node) { this.node = node; }
  get _set() {
    return new Set(String(this.node.getAttribute('class') || '').split(/\s+/).filter(Boolean));
  }
  contains(name) { return this._set.has(name); }
  add(name) { const s = this._set; s.add(name); this.node.setAttribute('class', Array.from(s).join(' ')); }
  remove(name) { const s = this._set; s.delete(name); this.node.setAttribute('class', Array.from(s).join(' ')); }
}

class Node {
  constructor(doc, tag) {
    this.ownerDocument = doc;
    this.tagName = String(tag).toUpperCase();
    this.attributes = {};
    this.children = [];
    this.parentNode = null;
    this.listeners = {};
    this._text = '';
    this._value = '';
    this.checked = false;
    this.disabled = false;
    this.classList = new ClassList(this);
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === 'disabled') { this.disabled = true; }
  }
  getAttribute(name) {
    if (name === 'disabled') { return this.disabled ? '' : null; }
    return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
  }
  removeAttribute(name) { delete this.attributes[name]; if (name === 'disabled') { this.disabled = false; } }
  get id() { return this.getAttribute('id') || ''; }
  set id(v) { this.setAttribute('id', v); }
  get value() { return this._value; }
  set value(v) { this._value = String(v); }
  get textContent() {
    if (this.children.length === 0) { return this._text; }
    return this.children.map((c) => c.textContent).join('');
  }
  set textContent(v) {
    this.children = [];
    this._text = String(v);
  }
  appendChild(child) {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  addEventListener(type, handler) {
    (this.listeners[type] = this.listeners[type] || []).push(handler);
  }
  dispatchEvent(event) {
    event = event || {};
    event.target = event.target || this;
    event.preventDefault = event.preventDefault || function () {};
    const handlers = (this.listeners[event.type] || []).slice();
    handlers.forEach((h) => h(event));
    return true;
  }
  click() { this.dispatchEvent({ type: 'click' }); }
  _walk(out) {
    out.push(this);
    this.children.forEach((c) => c._walk(out));
    return out;
  }
  querySelectorAll(selector) {
    return this._walk([]).filter((n) => n !== this && matchesSelector(n, selector));
  }
  querySelector(selector) {
    const found = this.querySelectorAll(selector);
    return found.length ? found[0] : null;
  }
}

function matchesSelector(node, selector) {
  selector = selector.trim();
  if (!selector) { return false; }
  if (selector.indexOf(',') !== -1) {
    return selector.split(',').some((part) => matchesSelector(node, part));
  }
  let m = selector.match(/^\[([\w-]+)\^=['"]?([^'"\]]*)['"]?\]$/);
  if (m) {
    const v = node.getAttribute(m[1]);
    return v !== null && v.indexOf(m[2]) === 0;
  }
  m = selector.match(/^\[([\w-]+)=['"]?([^'"\]]*)['"]?\]$/);
  if (m) { return node.getAttribute(m[1]) === m[2]; }
  m = selector.match(/^\[([\w-]+)\]$/);
  if (m) { return node.getAttribute(m[1]) !== null; }
  if (selector.startsWith('#')) { return node.id === selector.slice(1); }
  if (selector.startsWith('.')) { return node.classList.contains(selector.slice(1)); }
  return node.tagName === selector.toUpperCase();
}

class Document extends Node {
  constructor() { super(null, '#document'); this.ownerDocument = this; }
  createElement(tag) { return new Node(this, tag); }
  addEventListener() {}
}

// --- 解析 index.html 中的真实控件 --------------------------------------
function buildDocument(html) {
  const doc = new Document();
  const body = doc.createElement('body');
  doc.appendChild(body);

  const tagRe = /<(\/?)([a-zA-Z0-9]+)([^>]*?)(\/?)>/g;
  const stack = [body];
  let match;
  while ((match = tagRe.exec(html)) !== null) {
    const closing = match[1] === '/';
    const tag = match[2].toLowerCase();
    const attrsRaw = match[3] || '';
    const selfClosing = match[4] === '/';
    if (['!doctype', 'meta', 'link', 'br', 'hr', 'img', 'input'].includes(tag)) {
      if (tag === 'input') {
        const node = doc.createElement('input');
        applyAttrs(node, attrsRaw);
        stack[stack.length - 1].appendChild(node);
      }
      continue;
    }
    if (closing) {
      if (stack.length > 1) { stack.pop(); }
      continue;
    }
    const node = doc.createElement(tag);
    applyAttrs(node, attrsRaw);
    stack[stack.length - 1].appendChild(node);
    if (!selfClosing) { stack.push(node); }
  }
  return doc;
}

function applyAttrs(node, attrsRaw) {
  const attrRe = /([\w:-]+)(?:=("([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  let m;
  while ((m = attrRe.exec(attrsRaw)) !== null) {
    const name = m[1];
    const value = m[3] !== undefined ? m[3] : (m[4] !== undefined ? m[4] : (m[5] !== undefined ? m[5] : ''));
    node.setAttribute(name, value);
  }
}

// --- 页面可见状态快照 ---------------------------------------------------
function snapshot(doc) {
  const items = doc.querySelectorAll('[data-testid="todo-item"]').map((li) => ({
    id: li.getAttribute('data-id'),
    done: li.getAttribute('data-done') === 'true',
    title: (li.querySelector('[data-testid^="title-"]') || { textContent: '' }).textContent,
    hasToggle: !!li.querySelector('[data-testid^="toggle-"]'),
    hasEdit: !!li.querySelector('[data-testid^="edit-"]'),
    hasDelete: !!li.querySelector('[data-testid^="delete-"]')
  }));
  const text = (sel) => {
    const n = doc.querySelector(sel);
    return n ? n.textContent : null;
  };
  const disabled = (sel) => {
    const n = doc.querySelector(sel);
    return n ? !!n.disabled : null;
  };
  return {
    items,
    counts: {
      all: text('[data-testid="count-all"]'),
      undone: text('[data-testid="count-undone"]'),
      done: text('[data-testid="count-done"]')
    },
    status: text('#status'),
    filters: doc.querySelectorAll('[data-filter]').map((b) => ({
      filter: b.getAttribute('data-filter'),
      pressed: b.getAttribute('aria-pressed') === 'true',
      disabled: !!b.disabled
    })),
    controls: {
      input: disabled('#new-title'),
      add: disabled('#add-button')
    }
  };
}

const tick = () => new Promise((r) => setTimeout(r, 60));

function newPage(html) {
  const doc = buildDocument(html);
  global.document = doc;
  const TodoPage = require(path.resolve(appJsPath));
  const page = TodoPage.createPage(doc, { fetch: global.fetch, baseUrl: baseUrl });
  return { doc, page };
}

function submitAdd(doc, title) {
  const input = doc.querySelector('#new-title');
  input.value = title;
  doc.querySelector('#add-form').dispatchEvent({ type: 'submit' });
}

// --- 主流程 -------------------------------------------------------------
async function main() {
  const html = fs.readFileSync(htmlPath, 'utf8');
  global.window = global;

  const out = { steps: [] };
  const record = (name, doc) => out.steps.push({ name, state: snapshot(doc) });

  if (scenario === 'errors') {
    // 直接对真实 HTTP 接口发起非法请求，验证 400/404 错误路径。
    const call = async (method, p, body) => {
      const init = { method: method, headers: {} };
      if (body !== undefined) {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(body);
      }
      const res = await fetch(baseUrl + p, init);
      const payload = await res.json();
      return { status: res.status, payload: payload };
    };
    out.errors = {
      invalidFilter: await call('GET', '/todos?filter=bogus'),
      blankTitle: await call('POST', '/todos', { title: '   ' }),
      missingUpdate: await call('PUT', '/todos/does-not-exist', { title: '新标题' }),
      missingToggle: await call('PATCH', '/todos/does-not-exist', { done: true }),
      missingDelete: await call('DELETE', '/todos/does-not-exist'),
      unknownRoute: await call('GET', '/nope')
    };
    process.stdout.write(JSON.stringify({ done: true, result: out }) + '\n');
    process.exit(0);
  }

  const first = newPage(html);
  const doc = first.doc;
  const page = first.page;

  // 1. 健康检查通过前：控件禁用（NF1）
  const initPromise = page.init();
  record('before-health', doc);
  await initPromise;
  record('after-health', doc);

  if (scenario === 'reload') {
    out.reloaded = snapshot(doc);
    process.stdout.write(JSON.stringify({ done: true, result: out }) + '\n');
    process.exit(0);
  }

  // 2. 添加（F1）
  submitAdd(doc, '买牛奶');
  await tick();
  record('after-add', doc);

  // 3. 空白标题不能保存（F1）
  submitAdd(doc, '   ');
  await tick();
  record('after-blank-add', doc);

  // 4. 再添加一条并切换完成（F1/F3）
  submitAdd(doc, '写周报');
  await tick();
  record('after-add-second', doc);

  const firstToggle = doc.querySelector('[data-testid^="toggle-"]');
  firstToggle.checked = true;
  firstToggle.dispatchEvent({ type: 'change' });
  await tick();
  record('after-toggle', doc);

  // toggle 场景：记录 after-toggle 后立即快照结束，不再编辑/删除，
  // 以便 reload/restart 断言全量 2 项 / 1 done 的持久化状态。
  if (scenario === 'toggle') {
    out.reloaded = snapshot(doc);
    process.stdout.write(JSON.stringify({ done: true, result: out }) + '\n');
    process.exit(0);
  }

  // 5. 筛选（F3）
  doc.querySelector('[data-filter="undone"]').click();
  await tick();
  record('filter-undone', doc);
  doc.querySelector('[data-filter="done"]').click();
  await tick();
  record('filter-done', doc);
  doc.querySelector('[data-filter="all"]').click();
  await tick();
  record('filter-all', doc);

  // 6. 编辑标题（F2）
  const editButton = doc.querySelector('[data-testid^="edit-"]');
  editButton.click();
  const editId = editButton.getAttribute('data-testid').replace('edit-', '');
  const editInput = doc.querySelector('[data-testid="edit-input-' + editId + '"]');
  editInput.value = '买牛奶和面包';
  doc.querySelector('[data-testid="save-' + editId + '"]').click();
  await tick();
  record('after-edit', doc);

  // 7. 删除（F4）
  const deleteButton = doc.querySelector('[data-testid^="delete-"]');
  deleteButton.click();
  await tick();
  record('after-delete', doc);

  // 8. 刷新恢复：新建页面实例（模拟浏览器重新加载，F5）
  const second = newPage(html);
  await second.page.init();
  out.reloaded = snapshot(second.doc);

  process.stdout.write(JSON.stringify({ done: true, result: out }) + '\n');
  process.exit(0);
}

main().catch((err) => {
  process.stdout.write(JSON.stringify({ done: true, error: String(err && err.stack || err) }) + '\n');
  process.exit(1);
});
"""


class PageSession:
    """驱动 Node 页面脚本，页面脚本用真实 fetch 访问真实 HTTP 服务。"""

    def __init__(self, base_url: str, tmp_path: Path, scenario: str = "full") -> None:
        self.base_url = base_url
        self.tmp_path = tmp_path
        self.scenario = scenario
        self.proc: subprocess.Popen[str] | None = None

    def __enter__(self) -> Self:
        driver_path = self.tmp_path / "e2e_driver.js"
        driver_path.write_text(DRIVER, encoding="utf-8")
        self.proc = subprocess.Popen(
            [
                NODE,
                str(driver_path),
                str(APP_JS),
                str(INDEX_HTML),
                self.scenario,
                self.base_url,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return self

    def run(self) -> dict:
        assert self.proc is not None
        assert self.proc.stdout is not None
        stdout, stderr = self.proc.communicate(timeout=120)
        lines = [line for line in stdout.splitlines() if line.strip()]
        if not lines:
            raise AssertionError(f"页面脚本无输出: {stderr}")
        message = json.loads(lines[-1])
        if not message.get("done"):
            raise AssertionError(f"页面脚本未完成: {stdout}\n{stderr}")
        if "error" in message:
            raise AssertionError(f"页面脚本报错: {message['error']}\n{stderr}")
        return message["result"]

    def __exit__(self, *exc_info) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)


def _step(result: dict, name: str) -> dict:
    for step in result["steps"]:
        if step["name"] == name:
            return step["state"]
    raise AssertionError(f"缺少步骤: {name}")


def _titles(state: dict) -> list[str]:
    return [item["title"] for item in state["items"]]


def _persisted_titles(data_dir: Path) -> list[str]:
    """直接读取数据目录中的持久化文件，确认记录真实落盘。"""
    data_file = data_dir / "todos.json"
    if not data_file.exists():
        return []
    raw = json.loads(data_file.read_text(encoding="utf-8"))
    return [item["title"] for item in raw]


def _run_scenario(app: App, tmp_path: Path, scenario: str = "full") -> dict:
    """用真实 HTTP 服务 + 真实页面脚本跑一个场景。"""
    with HttpServer(app) as server:
        with PageSession(server.base_url, tmp_path, scenario=scenario) as session:
            return session.run()


@pytest.fixture(scope="module")
def e2e(tmp_path_factory):
    """跑一遍完整页面流程，返回页面快照与数据目录。"""
    tmp_path = tmp_path_factory.mktemp("e2e")
    data_dir = tmp_path / "data"
    app = create_app(AppConfig(data_dir))
    result = _run_scenario(app, tmp_path)
    return {"result": result, "data_dir": data_dir}


# --- NF1 健康检查通过后才允许交互 ---------------------------------------
def test_controls_disabled_before_health_check(e2e):
    state = _step(e2e["result"], "before-health")
    assert state["controls"]["input"] is True
    assert state["controls"]["add"] is True
    assert all(f["disabled"] for f in state["filters"])


def test_controls_enabled_after_health_check(e2e):
    state = _step(e2e["result"], "after-health")
    assert state["controls"]["input"] is False
    assert state["controls"]["add"] is False
    assert all(not f["disabled"] for f in state["filters"])
    assert state["items"] == []


# --- F1 添加 ------------------------------------------------------------
def test_add_todo_appears_in_list(e2e):
    state = _step(e2e["result"], "after-add")
    assert _titles(state) == ["买牛奶"]
    assert state["counts"] == {"all": "1", "undone": "1", "done": "0"}
    assert state["items"][0]["done"] is False


def test_blank_title_not_saved(e2e):
    state = _step(e2e["result"], "after-blank-add")
    assert _titles(state) == ["买牛奶"]
    assert state["counts"] == {"all": "1", "undone": "1", "done": "0"}
    # 空白标题被拒绝时页面给出明确提示，而不是静默失败
    assert state["status"] == "标题不能为空"


def test_second_add_keeps_order_and_controls(e2e):
    state = _step(e2e["result"], "after-add-second")
    assert _titles(state) == ["买牛奶", "写周报"]
    assert state["counts"] == {"all": "2", "undone": "2", "done": "0"}
    for item in state["items"]:
        assert item["hasToggle"] and item["hasEdit"] and item["hasDelete"]


# --- F3 切换完成状态与筛选 ----------------------------------------------
def test_toggle_updates_state_and_counts(e2e):
    state = _step(e2e["result"], "after-toggle")
    assert state["counts"] == {"all": "2", "undone": "1", "done": "1"}
    done_titles = [item["title"] for item in state["items"] if item["done"]]
    assert done_titles == ["买牛奶"]


def test_filter_undone(e2e):
    state = _step(e2e["result"], "filter-undone")
    assert _titles(state) == ["写周报"]
    assert state["counts"] == {"all": "2", "undone": "1", "done": "1"}
    assert [f["filter"] for f in state["filters"] if f["pressed"]] == ["undone"]


def test_filter_done(e2e):
    state = _step(e2e["result"], "filter-done")
    assert _titles(state) == ["买牛奶"]
    assert state["counts"] == {"all": "2", "undone": "1", "done": "1"}
    assert [f["filter"] for f in state["filters"] if f["pressed"]] == ["done"]


def test_filter_all(e2e):
    state = _step(e2e["result"], "filter-all")
    assert _titles(state) == ["买牛奶", "写周报"]
    assert [f["filter"] for f in state["filters"] if f["pressed"]] == ["all"]


# --- F2 编辑标题 --------------------------------------------------------
def test_edit_changes_only_target_title(e2e):
    state = _step(e2e["result"], "after-edit")
    assert _titles(state) == ["买牛奶和面包", "写周报"]
    assert state["counts"] == {"all": "2", "undone": "1", "done": "1"}


# --- F4 删除 ------------------------------------------------------------
def test_delete_removes_from_list_and_disk(e2e):
    state = _step(e2e["result"], "after-delete")
    assert _titles(state) == ["写周报"]
    assert state["counts"] == {"all": "1", "undone": "1", "done": "0"}
    assert _persisted_titles(e2e["data_dir"]) == ["写周报"]


# --- F5 刷新恢复 --------------------------------------------------------
def test_reload_restores_from_server(e2e):
    reloaded = e2e["result"]["reloaded"]
    assert _titles(reloaded) == ["写周报"]
    assert reloaded["counts"] == {"all": "1", "undone": "1", "done": "0"}
    assert reloaded["controls"]["add"] is False


def test_reload_restores_done_state(tmp_path):
    """通过页面控件切换完成状态后，新页面实例从服务端恢复该状态。"""
    data_dir = tmp_path / "data"
    app = create_app(AppConfig(data_dir))
    first = _run_scenario(app, tmp_path, scenario="toggle")
    assert _step(first, "after-toggle")["counts"] == {
        "all": "2",
        "undone": "1",
        "done": "1",
    }

    # 新页面实例（刷新）读取同一服务端
    reloaded = _run_scenario(app, tmp_path, scenario="reload")["reloaded"]
    assert reloaded["counts"] == {"all": "2", "undone": "1", "done": "1"}
    assert [item["title"] for item in reloaded["items"] if item["done"]] == ["买牛奶"]
    assert [item["title"] for item in reloaded["items"] if not item["done"]] == ["写周报"]


# --- F6 同数据目录重启后新上下文读取 ------------------------------------
def test_restart_with_same_data_dir_reads_previous_records(tmp_path):
    data_dir = tmp_path / "data"

    # 第一次启动：通过页面添加、切换、编辑、删除
    first_app = create_app(AppConfig(data_dir))
    first_result = _run_scenario(first_app, tmp_path)
    assert _titles(_step(first_result, "after-delete")) == ["写周报"]
    assert _persisted_titles(data_dir) == ["写周报"]

    # 模拟停止服务：丢弃旧 App 与旧页面，用同一数据目录重新装配
    del first_app
    restarted_app = create_app(AppConfig(data_dir))
    restarted_result = _run_scenario(restarted_app, tmp_path, scenario="reload")

    # 新上下文（新页面实例）在健康检查后读取到之前的记录
    after_health = _step(restarted_result, "after-health")
    assert _titles(after_health) == ["写周报"]
    assert after_health["counts"] == {"all": "1", "undone": "1", "done": "0"}
    assert after_health["controls"]["add"] is False
    assert _titles(restarted_result["reloaded"]) == ["写周报"]


def test_restart_preserves_done_state_and_counts(tmp_path):
    """页面切换完成状态后重启，新上下文仍读到正确的完成状态与计数。"""
    data_dir = tmp_path / "data"

    first_app = create_app(AppConfig(data_dir))
    first_result = _run_scenario(first_app, tmp_path, scenario="toggle")
    assert _step(first_result, "after-toggle")["counts"] == {
        "all": "2",
        "undone": "1",
        "done": "1",
    }
    del first_app

    restarted_app = create_app(AppConfig(data_dir))
    result = _run_scenario(restarted_app, tmp_path, scenario="reload")

    after_health = _step(result, "after-health")
    assert after_health["counts"] == {"all": "2", "undone": "1", "done": "1"}
    assert [item["title"] for item in after_health["items"] if item["done"]] == ["买牛奶"]
    assert [item["title"] for item in after_health["items"] if not item["done"]] == ["写周报"]


def test_restart_after_delete_keeps_record_absent(tmp_path):
    """页面删除后重启，被删记录在列表与持久化数据中都不存在。"""
    data_dir = tmp_path / "data"

    first_app = create_app(AppConfig(data_dir))
    first_result = _run_scenario(first_app, tmp_path)
    deleted_state = _step(first_result, "after-delete")
    assert _titles(deleted_state) == ["写周报"]
    deleted_ids = {item["id"] for item in _step(first_result, "after-add-second")["items"]}
    remaining_ids = {item["id"] for item in deleted_state["items"]}
    removed_ids = deleted_ids - remaining_ids
    assert len(removed_ids) == 1
    del first_app

    restarted_app = create_app(AppConfig(data_dir))
    result = _run_scenario(restarted_app, tmp_path, scenario="reload")

    after_health = _step(result, "after-health")
    assert _titles(after_health) == ["写周报"]
    assert _persisted_titles(data_dir) == ["写周报"]
    shown_ids = {item["id"] for item in after_health["items"]}
    assert shown_ids == remaining_ids
    assert not (removed_ids & shown_ids)


# --- C6 错误路径（真实 HTTP 状态码与 JSON 响应）-------------------------
def test_http_error_paths(tmp_path):
    data_dir = tmp_path / "data"
    app = create_app(AppConfig(data_dir))
    result = _run_scenario(app, tmp_path, scenario="errors")
    errors = result["errors"]

    assert errors["invalidFilter"]["status"] == 400
    assert errors["invalidFilter"]["payload"]["error"]

    assert errors["blankTitle"]["status"] == 400
    assert errors["blankTitle"]["payload"]["error"]
    # 空白标题未落盘
    assert _persisted_titles(data_dir) == []

    assert errors["missingUpdate"]["status"] == 404
    assert errors["missingUpdate"]["payload"]["error"]
    assert errors["missingToggle"]["status"] == 404
    assert errors["missingToggle"]["payload"]["error"]
    assert errors["missingDelete"]["status"] == 404
    assert errors["missingDelete"]["payload"]["error"]

    assert errors["unknownRoute"]["status"] == 404


# --- NF1 可重复启动与健康检查 ------------------------------------------
def test_repeated_startup_is_stable(tmp_path):
    data_dir = tmp_path / "data"
    for _ in range(3):
        app = create_app(AppConfig(data_dir))
        status, payload = app.api.health()
        assert status == 200
        assert payload["healthy"] is True


def test_unhealthy_health_keeps_page_disabled(tmp_path):
    """C7 契约：healthy=false 时页面控件保持禁用并提示。"""
    data_dir = tmp_path / "data"
    app = create_app(AppConfig(data_dir))
    app.store.data_dir.mkdir(parents=True, exist_ok=True)
    app.store.data_file.write_text("{not json", encoding="utf-8")

    # 先确认服务端健康检查确实报告不健康（C7 契约字段）
    status, payload = app.api.health()
    assert payload["healthy"] is False
    assert status != 200

    result = _run_scenario(app, tmp_path, scenario="reload")
    after_health = _step(result, "after-health")
    assert after_health["controls"]["input"] is True
    assert after_health["controls"]["add"] is True
    assert all(f["disabled"] for f in after_health["filters"])
    assert after_health["status"]
