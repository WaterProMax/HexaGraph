/*
 * T-04-R1 契约测试：页面脚本 src/static/app.js 的接口兼容性与回归。
 *
 * 用 Node 内置 test runner 加载真实页面脚本，在最小 DOM 上渲染真实控件，
 * 并把页面发出的请求转发给真实 Python 服务端（src.app.App），断言页面可见
 * 结果（列表项、data-done、复选框 checked、计数文本、筛选按钮状态）。
 *
 * 覆盖：
 * 1. 复选框 checked 与 data-done 一致（attribute 与 property 同时正确）；
 * 2. 在“未完成”筛选下勾选完成后刷新不丢失记录（回退到“全部”）；
 * 3. 在“已完成”筛选下取消完成后刷新不丢失记录；
 * 4. 原有接口回归：createPage / FILTERS 导出、data-testid 契约、健康检查前禁用。
 */
"use strict";

const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const ROOT = path.resolve(__dirname, "..");
const APP_JS = path.join(ROOT, "src", "static", "app.js");
const INDEX_HTML = path.join(ROOT, "src", "templates", "index.html");

// --- 最小 DOM 实现（与真实浏览器语义对齐：attribute 与 property 分离） ---
class ClassList {
  constructor(node) {
    this.node = node;
  }
  get _set() {
    return new Set(
      String(this.node.getAttribute("class") || "")
        .split(/\s+/)
        .filter(Boolean)
    );
  }
  contains(name) {
    return this._set.has(name);
  }
  add(name) {
    const s = this._set;
    s.add(name);
    this.node.setAttribute("class", Array.from(s).join(" "));
  }
  remove(name) {
    const s = this._set;
    s.delete(name);
    this.node.setAttribute("class", Array.from(s).join(" "));
  }
}

class Node {
  constructor(doc, tag) {
    this.ownerDocument = doc;
    this.tagName = String(tag).toUpperCase();
    this.attributes = {};
    this.children = [];
    this.parentNode = null;
    this.listeners = {};
    this._text = "";
    this._value = "";
    this._checked = false;
    this.disabled = false;
    this.classList = new ClassList(this);
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "disabled") {
      this.disabled = true;
    }
    if (name === "checked") {
      // 真实浏览器：设置 checked attribute 会同步 checked property。
      this._checked = true;
    }
  }
  getAttribute(name) {
    if (name === "disabled") {
      return this.disabled ? "" : null;
    }
    return Object.prototype.hasOwnProperty.call(this.attributes, name)
      ? this.attributes[name]
      : null;
  }
  removeAttribute(name) {
    delete this.attributes[name];
    if (name === "disabled") {
      this.disabled = false;
    }
    if (name === "checked") {
      this._checked = false;
    }
  }
  hasAttribute(name) {
    return this.getAttribute(name) !== null;
  }
  get checked() {
    return this._checked;
  }
  set checked(v) {
    this._checked = !!v;
  }
  get id() {
    return this.getAttribute("id") || "";
  }
  set id(v) {
    this.setAttribute("id", v);
  }
  get value() {
    return this._value;
  }
  set value(v) {
    this._value = String(v);
  }
  get textContent() {
    if (this.children.length === 0) {
      return this._text;
    }
    return this.children.map((c) => c.textContent).join("");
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
    (this.listeners[event.type] || []).slice().forEach((h) => h(event));
    return true;
  }
  click() {
    this.dispatchEvent({ type: "click" });
  }
  _walk(out) {
    out.push(this);
    this.children.forEach((c) => c._walk(out));
    return out;
  }
  querySelectorAll(selector) {
    return this._walk([]).filter(
      (n) => n !== this && matchesSelector(n, selector)
    );
  }
  querySelector(selector) {
    const found = this.querySelectorAll(selector);
    return found.length ? found[0] : null;
  }
}

function matchesSelector(node, selector) {
  selector = selector.trim();
  if (!selector) {
    return false;
  }
  if (selector.indexOf(",") !== -1) {
    return selector.split(",").some((part) => matchesSelector(node, part));
  }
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
  if (selector.startsWith("#")) {
    return node.id === selector.slice(1);
  }
  if (selector.startsWith(".")) {
    return node.classList.contains(selector.slice(1));
  }
  return node.tagName === selector.toUpperCase();
}

class Document extends Node {
  constructor() {
    super(null, "#document");
    this.ownerDocument = this;
  }
  createElement(tag) {
    return new Node(this, tag);
  }
  addEventListener() {}
}

function applyAttrs(node, attrsRaw) {
  const attrRe = /([\w:-]+)(?:=("([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  let m;
  while ((m = attrRe.exec(attrsRaw)) !== null) {
    const name = m[1];
    const value =
      m[3] !== undefined
        ? m[3]
        : m[4] !== undefined
        ? m[4]
        : m[5] !== undefined
        ? m[5]
        : "";
    node.setAttribute(name, value);
  }
}

function buildDocument(html) {
  const doc = new Document();
  const body = doc.createElement("body");
  doc.appendChild(body);
  const tagRe = /<(\/?)([a-zA-Z0-9]+)([^>]*?)(\/?)>/g;
  const stack = [body];
  let match;
  while ((match = tagRe.exec(html)) !== null) {
    const closing = match[1] === "/";
    const tag = match[2].toLowerCase();
    const attrsRaw = match[3] || "";
    const selfClosing = match[4] === "/";
    if (["!doctype", "meta", "link", "br", "hr", "img", "input"].includes(tag)) {
      if (tag === "input") {
        const node = doc.createElement("input");
        applyAttrs(node, attrsRaw);
        stack[stack.length - 1].appendChild(node);
      }
      continue;
    }
    if (closing) {
      if (stack.length > 1) {
        stack.pop();
      }
      continue;
    }
    const node = doc.createElement(tag);
    applyAttrs(node, attrsRaw);
    stack[stack.length - 1].appendChild(node);
    if (!selfClosing) {
      stack.push(node);
    }
  }
  return doc;
}

// --- 真实 Python 服务端桥接 --------------------------------------------
// 通过子进程调用真实 src.app.App，保证断言基于真实业务行为。
const PY_BRIDGE = `
import json, sys
from src.app import AppConfig, create_app
app = create_app(AppConfig(sys.argv[1]))
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    status, payload = app.dispatch(msg["method"], msg["path"], msg.get("body"))
    sys.stdout.write(json.dumps({"status": status, "payload": payload}, ensure_ascii=False) + "\\n")
    sys.stdout.flush()
`;

function createServerBridge(dataDir) {
  const { spawn } = require("node:child_process");
  const child = spawn("python", ["-c", PY_BRIDGE, dataDir], {
    cwd: ROOT,
    stdio: ["pipe", "pipe", "pipe"],
  });
  let buffer = "";
  const pending = [];
  child.stdout.setEncoding("utf8");
  child.stdout.on("data", (chunk) => {
    buffer += chunk;
    let idx;
    while ((idx = buffer.indexOf("\n")) !== -1) {
      const line = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 1);
      if (!line.trim()) {
        continue;
      }
      const resolve = pending.shift();
      if (resolve) {
        resolve(JSON.parse(line));
      }
    }
  });
  child.stderr.setEncoding("utf8");
  let stderr = "";
  child.stderr.on("data", (chunk) => {
    stderr += chunk;
  });
  return {
    call(method, url, body) {
      return new Promise((resolve, reject) => {
        pending.push(resolve);
        child.stdin.write(
          JSON.stringify({ method, path: url, body }) + "\n"
        );
        if (stderr) {
          reject(new Error(stderr));
        }
      });
    },
    close() {
      child.stdin.end();
      child.kill();
    },
  };
}

function makeFetch(bridge) {
  return function fakeFetch(url, init) {
    init = init || {};
    const method = (init.method || "GET").toUpperCase();
    const body = init.body ? JSON.parse(init.body) : undefined;
    return bridge.call(method, url, body).then((res) => ({
      status: res.status,
      json: () => Promise.resolve(res.payload),
    }));
  };
}

const tick = () => new Promise((r) => setTimeout(r, 60));

function snapshot(doc) {
  const items = doc.querySelectorAll('[data-testid="todo-item"]').map((li) => {
    const toggle = li.querySelector('[data-testid^="toggle-"]');
    return {
      id: li.getAttribute("data-id"),
      done: li.getAttribute("data-done") === "true",
      title: (li.querySelector('[data-testid^="title-"]') || { textContent: "" })
        .textContent,
      checked: toggle ? !!toggle.checked : null,
      checkedAttr: toggle ? toggle.getAttribute("checked") : null,
      hasToggle: !!toggle,
      hasEdit: !!li.querySelector('[data-testid^="edit-"]'),
      hasDelete: !!li.querySelector('[data-testid^="delete-"]'),
    };
  });
  const text = (sel) => {
    const n = doc.querySelector(sel);
    return n ? n.textContent : null;
  };
  return {
    items,
    counts: {
      all: text('[data-testid="count-all"]'),
      undone: text('[data-testid="count-undone"]'),
      done: text('[data-testid="count-done"]'),
    },
    status: text("#status"),
    filters: doc.querySelectorAll("[data-filter]").map((b) => ({
      filter: b.getAttribute("data-filter"),
      pressed: b.getAttribute("aria-pressed") === "true",
      disabled: !!b.disabled,
    })),
    controls: {
      input: doc.querySelector("#new-title").disabled,
      add: doc.querySelector("#add-button").disabled,
    },
  };
}

function loadPage(doc, fetchImpl) {
  const TodoPage = require(APP_JS);
  return TodoPage.createPage(doc, { fetch: fetchImpl });
}

function freshDoc() {
  return buildDocument(fs.readFileSync(INDEX_HTML, "utf8"));
}

// --- 测试 --------------------------------------------------------------
test("导出接口保持兼容：createPage 与 FILTERS", () => {
  const TodoPage = require(APP_JS);
  assert.strictEqual(typeof TodoPage.createPage, "function");
  assert.deepStrictEqual(TodoPage.FILTERS, ["all", "undone", "done"]);
  const doc = freshDoc();
  const page = TodoPage.createPage(doc, { fetch: () => Promise.resolve({ status: 200, json: () => Promise.resolve({}) }) });
  for (const name of [
    "init",
    "refresh",
    "addTodo",
    "saveTitle",
    "toggleTodo",
    "deleteTodo",
    "setFilter",
    "render",
  ]) {
    assert.strictEqual(typeof page[name], "function", `缺少方法 ${name}`);
  }
});

test("健康检查前控件禁用，通过后启用", async () => {
  const bridge = createServerBridge(fs.mkdtempSync(path.join(require("node:os").tmpdir(), "t04-")));
  try {
    const doc = freshDoc();
    const page = loadPage(doc, makeFetch(bridge));
    const initPromise = page.init();
    const before = snapshot(doc);
    assert.strictEqual(before.controls.input, true);
    assert.strictEqual(before.controls.add, true);
    assert.ok(before.filters.every((f) => f.disabled));
    await initPromise;
    const after = snapshot(doc);
    assert.strictEqual(after.controls.input, false);
    assert.strictEqual(after.controls.add, false);
    assert.ok(after.filters.every((f) => !f.disabled));
  } finally {
    bridge.close();
  }
});

test("复选框 checked 与 data-done 一致（刷新恢复完成状态）", async () => {
  const dataDir = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "t04-"));
  const bridge = createServerBridge(dataDir);
  try {
    // 通过真实服务端预置数据：一条已完成、一条未完成。
    const created = await bridge.call("POST", "/todos", { title: "已完成项" });
    assert.strictEqual(created.status, 201);
    const doneId = created.payload.todo.id;
    const patched = await bridge.call("PATCH", "/todos/" + doneId, { done: true });
    assert.strictEqual(patched.status, 200);
    const second = await bridge.call("POST", "/todos", { title: "未完成项" });
    assert.strictEqual(second.status, 201);

    const doc = freshDoc();
    const page = loadPage(doc, makeFetch(bridge));
    await page.init();
    const state = snapshot(doc);
    assert.deepStrictEqual(state.counts, { all: "2", undone: "1", done: "1" });
    assert.strictEqual(state.items.length, 2);
    for (const item of state.items) {
      assert.strictEqual(
        item.checked,
        item.done,
        `复选框状态与 data-done 不一致: ${item.title}`
      );
      if (item.done) {
        assert.strictEqual(item.checkedAttr, "checked");
      } else {
        assert.strictEqual(item.checkedAttr, null);
      }
    }
    const doneTitles = state.items.filter((i) => i.done).map((i) => i.title);
    assert.deepStrictEqual(doneTitles, ["已完成项"]);
  } finally {
    bridge.close();
  }
});

test("在“未完成”筛选下勾选完成后刷新不丢失记录", async () => {
  const dataDir = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "t04-"));
  const bridge = createServerBridge(dataDir);
  try {
    const doc = freshDoc();
    const page = loadPage(doc, makeFetch(bridge));
    await page.init();

    const input = doc.querySelector("#new-title");
    input.value = "买牛奶";
    doc.querySelector("#add-form").dispatchEvent({ type: "submit" });
    await tick();
    input.value = "写周报";
    doc.querySelector("#add-form").dispatchEvent({ type: "submit" });
    await tick();

    // 切到“未完成”，两条都在。
    doc.querySelector('[data-filter="undone"]').click();
    await tick();
    let state = snapshot(doc);
    assert.deepStrictEqual(
      state.items.map((i) => i.title),
      ["买牛奶", "写周报"]
    );

    // 勾选第一条完成：记录不应从列表消失。
    const toggle = doc.querySelector('[data-testid^="toggle-"]');
    toggle.checked = true;
    toggle.dispatchEvent({ type: "change" });
    await tick();

    state = snapshot(doc);
    assert.deepStrictEqual(state.counts, { all: "2", undone: "1", done: "1" });
    assert.strictEqual(state.items.length, 2, "切换后刷新丢失了记录");
    const doneItem = state.items.find((i) => i.title === "买牛奶");
    assert.ok(doneItem, "已完成记录应仍在列表中");
    assert.strictEqual(doneItem.done, true);
    assert.strictEqual(doneItem.checked, true);
    const pressed = state.filters.filter((f) => f.pressed).map((f) => f.filter);
    assert.deepStrictEqual(pressed, ["all"]);
  } finally {
    bridge.close();
  }
});

test("在“已完成”筛选下取消完成后刷新不丢失记录", async () => {
  const dataDir = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "t04-"));
  const bridge = createServerBridge(dataDir);
  try {
    const created = await bridge.call("POST", "/todos", { title: "已完成项" });
    const id = created.payload.todo.id;
    await bridge.call("PATCH", "/todos/" + id, { done: true });

    const doc = freshDoc();
    const page = loadPage(doc, makeFetch(bridge));
    await page.init();

    doc.querySelector('[data-filter="done"]').click();
    await tick();
    let state = snapshot(doc);
    assert.deepStrictEqual(state.items.map((i) => i.title), ["已完成项"]);
    assert.strictEqual(state.items[0].checked, true);

    const toggle = doc.querySelector('[data-testid^="toggle-"]');
    toggle.checked = false;
    toggle.dispatchEvent({ type: "change" });
    await tick();

    state = snapshot(doc);
    assert.deepStrictEqual(state.counts, { all: "1", undone: "1", done: "0" });
    assert.strictEqual(state.items.length, 1, "取消完成后刷新丢失了记录");
    assert.strictEqual(state.items[0].done, false);
    assert.strictEqual(state.items[0].checked, false);
    const pressed = state.filters.filter((f) => f.pressed).map((f) => f.filter);
    assert.deepStrictEqual(pressed, ["all"]);
  } finally {
    bridge.close();
  }
});

test("data-testid 契约保持不变", async () => {
  const dataDir = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "t04-"));
  const bridge = createServerBridge(dataDir);
  try {
    const doc = freshDoc();
    const page = loadPage(doc, makeFetch(bridge));
    await page.init();
    const input = doc.querySelector("#new-title");
    input.value = "契约项";
    doc.querySelector("#add-form").dispatchEvent({ type: "submit" });
    await tick();

    const item = doc.querySelector('[data-testid="todo-item"]');
    assert.ok(item, "缺少 todo-item");
    const id = item.getAttribute("data-id");
    assert.ok(doc.querySelector('[data-testid="toggle-' + id + '"]'));
    assert.ok(doc.querySelector('[data-testid="title-' + id + '"]'));
    assert.ok(doc.querySelector('[data-testid="edit-' + id + '"]'));
    assert.ok(doc.querySelector('[data-testid="delete-' + id + '"]'));
    assert.strictEqual(item.getAttribute("data-done"), "false");
  } finally {
    bridge.close();
  }
});
