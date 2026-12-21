"""T-04 页面渲染与交互测试（F5 刷新恢复、NF2 可观测断言）。

测试方式：用 Node 加载真实页面脚本 ``src/static/app.js``，在最小 DOM 上渲染
``src/templates/index.html`` 中的真实控件，并把页面发出的 HTTP 请求转发给真实
的 Python 服务端（``src.app.App``，即 C6/C7 实现）。所有断言都基于页面控件与
可见结果（列表项、计数文本、控件 disabled 状态），不以 HTTP 状态码或源码自报
代替业务断言。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Self

import pytest

from src.app import AppConfig, create_app

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "src" / "static" / "app.js"
INDEX_HTML = ROOT / "src" / "templates" / "index.html"

NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="需要 node 运行页面脚本")


# --- 页面驱动脚本 --------------------------------------------------------
# 该脚本在 Node 中执行：构造最小 DOM、加载真实 app.js、把 fetch 转发给
# Python 服务端（通过 stdin/stdout 的 JSON 行协议），最后输出页面可见状态。
# 场景由命令行参数选择：full（完整交互流程）或 reload（仅加载后快照）。
DRIVER = r"""
const fs = require('fs');
const path = require('path');
const readline = require('readline');

const appJsPath = process.argv[2];
const htmlPath = process.argv[3];
const scenario = process.argv[4] || 'full';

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
  _matches(selector) {
    return matchesSelector(this, selector);
  }
  querySelectorAll(selector) {
    return this._walk([]).filter((n) => n !== this && n._matches(selector));
  }
  querySelector(selector) {
    const found = this.querySelectorAll(selector);
    return found.length ? found[0] : null;
  }
}

function matchesSelector(node, selector) {
  selector = selector.trim();
  if (!selector) { return false; }
  // 支持逗号分隔的简单选择器列表
  if (selector.indexOf(',') !== -1) {
    return selector.split(',').some((part) => matchesSelector(node, part));
  }
  // 支持 [attr^='value'] 前缀匹配
  let m = selector.match(/^\[([\w-]+)\^=['"]?([^'"\]]*)['"]?\]$/);
  if (m) {
    const v = node.getAttribute(m[1]);
    return v !== null && v.indexOf(m[2]) === 0;
  }
  m = selector.match(/^\[([\w-]+)=['"]?([^'"\]]*)['"]?\]$/);
  if (m) {
    return node.getAttribute(m[1]) === m[2];
  }
  m = selector.match(/^\[([\w-]+)\]$/);
  if (m) {
    return node.getAttribute(m[1]) !== null;
  }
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

// --- 与 Python 服务端通信 ----------------------------------------------
const rl = readline.createInterface({ input: process.stdin });
const pending = new Map();
let seq = 0;

function serverCall(method, path, body) {
  return new Promise((resolve) => {
    const id = ++seq;
    pending.set(id, resolve);
    process.stdout.write(JSON.stringify({ id, method, path, body }) + '\n');
  });
}

rl.on('line', (line) => {
  const msg = JSON.parse(line);
  const resolve = pending.get(msg.id);
  if (resolve) {
    pending.delete(msg.id);
    resolve({ status: msg.status, payload: msg.payload });
  }
});

function fakeFetch(url, init) {
  init = init || {};
  const method = (init.method || 'GET').toUpperCase();
  const body = init.body ? JSON.parse(init.body) : undefined;
  return serverCall(method, url, body).then((res) => ({
    status: res.status,
    json: () => Promise.resolve(res.payload)
  }));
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

const tick = () => new Promise((r) => setTimeout(r, 30));

// --- 主流程 -------------------------------------------------------------
async function main() {
  const html = fs.readFileSync(htmlPath, 'utf8');
  const doc = buildDocument(html);
  global.document = doc;
  global.window = global;
  global.fetch = fakeFetch;

  const TodoPage = require(path.resolve(appJsPath));
  const page = TodoPage.createPage(doc, { fetch: fakeFetch });

  const out = { steps: [] };
  const record = (name) => out.steps.push({ name, state: snapshot(doc) });

  // 1. 健康检查通过前：控件禁用
  const initPromise = page.init();
  record('before-health');
  await initPromise;
  record('after-health');

  if (scenario === 'reload') {
    out.reloaded = snapshot(doc);
    process.stdout.write(JSON.stringify({ done: true, result: out }) + '\n');
    process.exit(0);
  }

  // 2. 添加
  const input = doc.querySelector('#new-title');
  input.value = '买牛奶';
  doc.querySelector('#add-form').dispatchEvent({ type: 'submit' });
  await tick();
  record('after-add');

  // 3. 空白标题不能保存
  input.value = '   ';
  doc.querySelector('#add-form').dispatchEvent({ type: 'submit' });
  await tick();
  record('after-blank-add');

  // 4. 再添加一条并切换完成
  input.value = '写周报';
  doc.querySelector('#add-form').dispatchEvent({ type: 'submit' });
  await tick();
  record('after-add-second');

  const firstToggle = doc.querySelector('[data-testid^="toggle-"]');
  firstToggle.checked = true;
  firstToggle.dispatchEvent({ type: 'change' });
  await tick();
  record('after-toggle');

  // 5. 筛选
  doc.querySelector('[data-filter="undone"]').click();
  await tick();
  record('filter-undone');
  doc.querySelector('[data-filter="done"]').click();
  await tick();
  record('filter-done');
  doc.querySelector('[data-filter="all"]').click();
  await tick();
  record('filter-all');

  // 6. 编辑标题
  const editButton = doc.querySelector('[data-testid^="edit-"]');
  editButton.click();
  const editId = editButton.getAttribute('data-testid').replace('edit-', '');
  const editInput = doc.querySelector('[data-testid="edit-input-' + editId + '"]');
  editInput.value = '买牛奶和面包';
  doc.querySelector('[data-testid="save-' + editId + '"]').click();
  await tick();
  record('after-edit');

  // 7. 删除
  const deleteButton = doc.querySelector('[data-testid^="delete-"]');
  deleteButton.click();
  await tick();
  record('after-delete');

  // 8. 刷新恢复：新建页面实例（模拟浏览器重新加载）
  const doc2 = buildDocument(html);
  global.document = doc2;
  const page2 = TodoPage.createPage(doc2, { fetch: fakeFetch });
  await page2.init();
  out.reloaded = snapshot(doc2);

  process.stdout.write(JSON.stringify({ done: true, result: out }) + '\n');
  process.exit(0);
}

main().catch((err) => {
  process.stdout.write(JSON.stringify({ done: true, error: String(err && err.stack || err) }) + '\n');
  process.exit(1);
});
"""


class PageSession:
    """驱动 Node 页面脚本，并把页面请求转发给真实 Python 服务端。"""

    def __init__(self, app, tmp_path: Path, scenario: str = "full") -> None:
        self.app = app
        self.tmp_path = tmp_path
        self.scenario = scenario
        self.proc: subprocess.Popen[str] | None = None

    def __enter__(self) -> Self:
        driver_path = self.tmp_path / "driver.js"
        driver_path.write_text(DRIVER, encoding="utf-8")
        self.proc = subprocess.Popen(
            [NODE, str(driver_path), str(APP_JS), str(INDEX_HTML), self.scenario],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return self

    def run(self) -> dict:
        assert self.proc is not None
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                stderr = self.proc.stderr.read() if self.proc.stderr else ""
                raise AssertionError(f"页面脚本异常退出: {stderr}")
            message = json.loads(line)
            if message.get("done"):
                self.proc.wait(timeout=10)
                if "error" in message:
                    raise AssertionError(f"页面脚本报错: {message['error']}")
                return message["result"]
            status, payload = self.app.dispatch(
                message["method"], message["path"], message.get("body")
            )
            reply = {"id": message["id"], "status": status, "payload": payload}
            self.proc.stdin.write(json.dumps(reply, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def __exit__(self, *exc_info) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)


@pytest.fixture(scope="module")
def page_result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("page")
    app = create_app(AppConfig(tmp_path / "data"))
    with PageSession(app, tmp_path) as page_session:
        return page_session.run()


def _step(result: dict, name: str) -> dict:
    for step in result["steps"]:
        if step["name"] == name:
            return step["state"]
    raise AssertionError(f"缺少步骤: {name}")


# --- 页面结构 ------------------------------------------------------------
def test_page_has_required_controls():
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert 'data-testid="add-form"' in html
    assert 'data-testid="new-title"' in html
    assert 'data-testid="add-button"' in html
    for name in ("all", "undone", "done"):
        assert f'data-filter="{name}"' in html
    assert 'data-testid="todo-list"' in html
    assert 'data-testid="count-all"' in html
    assert 'data-testid="count-undone"' in html
    assert 'data-testid="count-done"' in html
    assert "/static/app.js" in html


def test_page_script_exists():
    source = APP_JS.read_text(encoding="utf-8")
    assert "createPage" in source
    assert "/health" in source
    assert "/todos" in source


# --- 健康检查前禁用交互 --------------------------------------------------
def test_controls_disabled_before_health_check(page_result):
    state = _step(page_result, "before-health")
    assert state["controls"]["input"] is True
    assert state["controls"]["add"] is True
    assert all(f["disabled"] for f in state["filters"])


def test_controls_enabled_after_health_check(page_result):
    state = _step(page_result, "after-health")
    assert state["controls"]["input"] is False
    assert state["controls"]["add"] is False
    assert all(not f["disabled"] for f in state["filters"])


# --- 添加 ----------------------------------------------------------------
def test_add_todo_shows_in_list(page_result):
    state = _step(page_result, "after-add")
    assert [item["title"] for item in state["items"]] == ["买牛奶"]
    assert state["counts"] == {"all": "1", "undone": "1", "done": "0"}


def test_blank_title_not_saved(page_result):
    state = _step(page_result, "after-blank-add")
    assert [item["title"] for item in state["items"]] == ["买牛奶"]
    assert state["counts"]["all"] == "1"
    assert state["status"]


def test_each_item_has_toggle_edit_delete(page_result):
    state = _step(page_result, "after-add-second")
    assert len(state["items"]) == 2
    for item in state["items"]:
        assert item["hasToggle"] and item["hasEdit"] and item["hasDelete"]


# --- 切换与筛选 ----------------------------------------------------------
def test_toggle_updates_counts(page_result):
    state = _step(page_result, "after-toggle")
    assert state["counts"] == {"all": "2", "undone": "1", "done": "1"}
    done_items = [item for item in state["items"] if item["done"]]
    assert [item["title"] for item in done_items] == ["买牛奶"]


def test_filter_undone_shows_only_undone(page_result):
    state = _step(page_result, "filter-undone")
    assert [item["title"] for item in state["items"]] == ["写周报"]
    assert state["counts"] == {"all": "2", "undone": "1", "done": "1"}
    pressed = [f["filter"] for f in state["filters"] if f["pressed"]]
    assert pressed == ["undone"]


def test_filter_done_shows_only_done(page_result):
    state = _step(page_result, "filter-done")
    assert [item["title"] for item in state["items"]] == ["买牛奶"]
    pressed = [f["filter"] for f in state["filters"] if f["pressed"]]
    assert pressed == ["done"]


def test_filter_all_shows_everything(page_result):
    state = _step(page_result, "filter-all")
    assert [item["title"] for item in state["items"]] == ["买牛奶", "写周报"]


# --- 编辑 ----------------------------------------------------------------
def test_edit_updates_only_target_title(page_result):
    state = _step(page_result, "after-edit")
    titles = [item["title"] for item in state["items"]]
    assert titles == ["买牛奶和面包", "写周报"]
    assert state["counts"]["all"] == "2"


# --- 删除 ----------------------------------------------------------------
def test_delete_removes_item(page_result):
    state = _step(page_result, "after-delete")
    assert [item["title"] for item in state["items"]] == ["写周报"]
    assert state["counts"] == {"all": "1", "undone": "1", "done": "0"}


# --- F5 刷新恢复 ---------------------------------------------------------
def test_reload_restores_records_from_server(page_result):
    reloaded = page_result["reloaded"]
    assert [item["title"] for item in reloaded["items"]] == ["写周报"]
    assert reloaded["counts"] == {"all": "1", "undone": "1", "done": "0"}
    assert reloaded["controls"]["add"] is False


def test_reload_restores_done_state(tmp_path):
    app = create_app(AppConfig(tmp_path / "data"))
    _, created = app.api.add_todo({"title": "已完成项"})
    app.api.set_done(created["todo"]["id"], {"done": True})
    app.api.add_todo({"title": "未完成项"})
    with PageSession(app, tmp_path, scenario="reload") as page_session:
        result = page_session.run()
    reloaded = result["reloaded"]
    assert reloaded["counts"] == {"all": "2", "undone": "1", "done": "1"}
    done_titles = [item["title"] for item in reloaded["items"] if item["done"]]
    assert done_titles == ["已完成项"]


# --- 健康检查失败时禁用交互 ----------------------------------------------
def test_unhealthy_server_keeps_controls_disabled(tmp_path):
    app = create_app(AppConfig(tmp_path / "data"))
    app.store.data_dir.mkdir(parents=True, exist_ok=True)
    app.store.data_file.write_text("{not json", encoding="utf-8")
    with PageSession(app, tmp_path, scenario="reload") as page_session:
        result = page_session.run()
    after = _step(result, "after-health")
    assert after["controls"]["input"] is True
    assert after["controls"]["add"] is True
    assert all(f["disabled"] for f in after["filters"])
    assert after["status"]
