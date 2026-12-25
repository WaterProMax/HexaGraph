'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const { spawn } = require('node:child_process');

const ROOT = path.join(__dirname, '..');
const vm = require('node:vm');
const APP_SRC = fs.readFileSync(path.join(ROOT, 'public', 'app.js'), 'utf8');

let child = null;
let tmpDir = '';
let baseUrl = '';
const sockets = new Set();

function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.unref();
    probe.on('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForHealth(deadlineMs) {
  const started = Date.now();
  while (Date.now() - started < deadlineMs) {
    try {
      const res = await fetch(`${baseUrl}/health`);
      if (res.status === 200) {
        await res.json();
        return;
      }
    } catch (err) {
      /* 服务尚未就绪 */
    }
    await sleep(100);
  }
  throw new Error('服务在 10 秒内未就绪');
}

async function api(pathname, options) {
  const res = await fetch(`${baseUrl}${pathname}`, options);
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch (err) {
    json = null;
  }
  return { res, text, json };
}

function postJson(pathname, body) {
  return api(pathname, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

before(async () => {
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'lumen-ui-'));
  const port = await freePort();
  baseUrl = `http://127.0.0.1:${port}`;
  child = spawn('node', ['server.js'], {
    cwd: ROOT,
    env: {
      ...process.env,
      HOST: '127.0.0.1',
      PORT: String(port),
      HEXAGRAPH_DATA_DIR: tmpDir,
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', () => {});
  child.stderr.on('data', () => {});
  await waitForHealth(10000);
});

after(async () => {
  if (child && child.exitCode === null && child.signalCode === null) {
    const exited = new Promise((resolve) => child.once('exit', resolve));
    child.kill('SIGTERM');
    const timer = setTimeout(() => {
      try {
        child.kill('SIGKILL');
      } catch (err) {
        /* ignore */
      }
    }, 2000);
    await exited;
    clearTimeout(timer);
  }
  for (const socket of sockets) {
    try {
      socket.destroy();
    } catch (err) {
      /* ignore */
    }
  }
  sockets.clear();
  if (tmpDir) {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('GET / 返回页面骨架', async () => {
  const { res, text } = await api('/');
  assert.strictEqual(res.status, 200);
  assert.match(res.headers.get('content-type') || '', /text\/html/);
  assert.ok(text.includes('id="name"'), '页面应包含昵称输入');
  assert.ok(text.includes('id="wallet"'), '页面应包含票夹按钮');
});

test('GET /api/shows 返回场次数组且含默认场', async () => {
  const { res, json } = await api('/api/shows');
  assert.strictEqual(res.status, 200);
  assert.ok(Array.isArray(json), 'shows 应为数组');
  const def = json.find((item) => item && item.id === 'm1-d1-t1');
  assert.ok(def, '应包含默认场 m1-d1-t1');
  assert.strictEqual(def.time, '14:00');
  assert.strictEqual(def.isDefault, true);
});

test('GET /api/shows/m1-d1-t1/seats 返回座位图，A1 已售', async () => {
  const { res, json } = await api('/api/shows/m1-d1-t1/seats');
  assert.strictEqual(res.status, 200);
  assert.ok(Array.isArray(json.seats), 'seats 应为数组');
  const a1 = json.seats.find((seat) => seat.label === 'A1');
  assert.ok(a1, '应包含 A1');
  assert.strictEqual(a1.status, 'sold');
});

test('空昵称锁座返回 400 且提示请输入昵称', async () => {
  const { res, json } = await postJson('/api/holds', {
    showId: 'm1-d1-t1',
    name: '',
    seats: ['A2'],
  });
  assert.strictEqual(res.status, 400);
  assert.ok(json && typeof json.error === 'string');
  assert.ok(json.error.includes('请输入昵称'), `错误信息应含“请输入昵称”，实际：${json.error}`);
});

let holdId = '';
let orderId = '';

test('有效锁座返回凭据与金额 116', async () => {
  const { res, json } = await postJson('/api/holds', {
    showId: 'm1-d1-t1',
    name: '测试',
    seats: ['A2', 'C3'],
  });
  assert.strictEqual(res.status, 200);
  assert.ok(json && typeof json.holdId === 'string' && json.holdId.length > 0);
  assert.strictEqual(json.amount, 116);
  holdId = json.holdId;
});

test('出票返回票面对象本身', async () => {
  const { res, json } = await postJson('/api/orders', { holdId });
  assert.strictEqual(res.status, 200);
  assert.ok(json && typeof json.id === 'string' && json.id.length > 0);
  assert.strictEqual(json.status, 'issued');
  assert.ok(Array.isArray(json.seats));
  assert.ok(json.seats.includes('A2'));
  assert.ok(json.seats.includes('C3'));
  orderId = json.id;
});

test('出票后 A2 变为已售', async () => {
  const { res, json } = await api('/api/shows/m1-d1-t1/seats');
  assert.strictEqual(res.status, 200);
  const a2 = json.seats.find((seat) => seat.label === 'A2');
  assert.ok(a2);
  assert.strictEqual(a2.status, 'sold');
});

test('票夹查询返回已出票且可退', async () => {
  const { res, json } = await api(`/api/orders?name=${encodeURIComponent('测试')}`);
  assert.strictEqual(res.status, 200);
  assert.ok(Array.isArray(json.orders));
  const first = json.orders[0];
  assert.ok(first);
  assert.strictEqual(first.statusLabel, '已出票');
  assert.strictEqual(first.refundable, true);
});

test('退票成功并释放座位', async () => {
  const refund = await postJson(`/api/orders/${encodeURIComponent(orderId)}/refund`, {
    name: '测试',
  });
  assert.strictEqual(refund.res.status, 200);

  const list = await api(`/api/orders?name=${encodeURIComponent('测试')}`);
  assert.strictEqual(list.res.status, 200);
  const first = list.json.orders[0];
  assert.strictEqual(first.statusLabel, '已退票');
  assert.strictEqual(first.refundable, false);

  const seats = await api('/api/shows/m1-d1-t1/seats');
  assert.strictEqual(seats.res.status, 200);
  const a2 = seats.json.seats.find((seat) => seat.label === 'A2');
  const c3 = seats.json.seats.find((seat) => seat.label === 'C3');
  assert.strictEqual(a2.status, 'free');
  assert.strictEqual(c3.status, 'free');
});

test('重复退同一订单返回 409', async () => {
  const again = await postJson(`/api/orders/${encodeURIComponent(orderId)}/refund`, {
    name: '测试',
  });
  assert.strictEqual(again.res.status, 409);
  assert.ok(again.json && typeof again.json.error === 'string');
});

/* ============================================================
 * B) 前端逻辑测试（node:vm 沙箱）
 * ============================================================ */

function makeClassList(node) {
  const set = new Set();
  return {
    add(c) {
      set.add(c);
      node._classes = Array.from(set).join(' ');
    },
    remove(c) {
      set.delete(c);
      node._classes = Array.from(set).join(' ');
    },
    contains(c) {
      return set.has(c);
    },
    toggle(c) {
      if (set.has(c)) set.delete(c);
      else set.add(c);
    }
  };
}

function makeNode(tag, id) {
  const node = {
    tagName: (tag || 'div').toUpperCase(),
    id: id || '',
    children: [],
    attributes: {},
    dataset: {},
    style: {},
    value: '',
    textContent: '',
    innerHTML: '',
    disabled: false,
    type: '',
    _listeners: {},
    _classes: '',
    className: '',
    focus() {
      node._focused = true;
    },
    appendChild(child) {
      node.children.push(child);
      return child;
    },
    setAttribute(k, v) {
      node.attributes[k] = String(v);
      if (k === 'data-state') node.dataset.state = String(v);
      if (k === 'data-label') node.dataset.label = String(v);
      if (k === 'data-show-id') node.dataset.showId = String(v);
      if (k === 'data-order-id') node.dataset.orderId = String(v);
    },
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(node.attributes, k) ? node.attributes[k] : null;
    },
    addEventListener(type, fn) {
      (node._listeners[type] = node._listeners[type] || []).push(fn);
    },
    dispatch(type, evt) {
      (node._listeners[type] || []).forEach((fn) => fn(evt || {}));
    },
    querySelector() {
      return null;
    },
    querySelectorAll() {
      return [];
    }
  };
  let _html = '';
  Object.defineProperty(node, 'innerHTML', {
    get() { return _html; },
    set(v) {
      _html = String(v);
      if (_html === '') node.children.length = 0;
    }
  });
  node.classList = makeClassList(node);
  return node;
}

function makeStorage() {
  const map = new Map();
  return {
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(k, String(v));
    },
    removeItem(k) {
      map.delete(k);
    },
    clear() {
      map.clear();
    },
    _map: map
  };
}

function buildSeats(showId, overrides) {
  const rows = ['A', 'B', 'C', 'D', 'E', 'F'];
  const seats = [];
  rows.forEach((row) => {
    for (let n = 1; n <= 8; n += 1) {
      const label = row + n;
      let status = 'free';
      if (showId === 'm1-d1-t1' && label === 'A1') status = 'sold';
      if (overrides && overrides[label]) status = overrides[label];
      seats.push({
        id: 'seat-' + label,
        label,
        row,
        number: n,
        price: row === 'A' || row === 'B' ? 48 : 68,
        status
      });
    }
  });
  return {
    show: { id: showId, title: '潮汐之后', dayLabel: '第 1 天', time: '14:00' },
    rows: 6,
    seatsPerRow: 8,
    aisleAfter: 4,
    seats
  };
}

function buildShows() {
  const shows = [];
  const films = [
    { id: 'm1', title: '潮汐之后' },
    { id: 'm2', title: '高架夜行' },
    { id: 'm3', title: '风的背面' }
  ];
  films.forEach((film) => {
    [1, 2].forEach((day) => {
      ['t1', 't2'].forEach((slot) => {
        shows.push({
          id: `${film.id}-d${day}-${slot}`,
          title: film.title,
          dayLabel: `第 ${day} 天`,
          time: slot === 't1' ? '14:00' : '19:30',
          isDefault: film.id === 'm1' && day === 1 && slot === 't1',
          seatCount: 48,
          availability: 47
        });
      });
    });
  });
  return shows;
}

function defaultFetch(calls, seatOverrides) {
  return function (url, init) {
    calls.push({ url, init });
    const method = (init && init.method) || 'GET';
    const body = init && init.body ? JSON.parse(init.body) : null;
    let payload;
    let status = 200;
    if (url === '/api/shows') {
      payload = buildShows();
    } else if (/^\/api\/shows\/[^/]+\/seats$/.test(url)) {
      const showId = url.split('/')[3];
      payload = buildSeats(showId, seatOverrides);
    } else if (url === '/api/holds' && method === 'POST') {
      payload = {
        holdId: 'hold-1',
        amount: 116,
        expiresAt: new Date(Date.now() + 180000).toISOString(),
        showId: body.showId,
        name: body.name,
        seats: body.seats
      };
    } else if (url === '/api/orders' && method === 'POST') {
      payload = {
        id: 'T-100',
        orderId: 'T-100',
        status: 'issued',
        name: '测试观众',
        showId: 'm1-d1-t1',
        title: '潮汐之后',
        time: '第 1 天 14:00',
        seats: ['A2', 'C3'],
        seatLabels: ['A2', 'C3'],
        amount: 116,
        createdAt: new Date().toISOString()
      };
    } else if (url.indexOf('/api/orders?name=') === 0) {
      payload = {
        name: '测试观众',
        orders: [
          {
            id: 'T-100',
            status: 'issued',
            statusLabel: '已出票',
            title: '潮汐之后',
            time: '第 1 天 14:00',
            seats: ['A2', 'C3'],
            amount: 116,
            createdAt: new Date().toISOString()
          }
        ]
      };
    } else if (/^\/api\/orders\/[^/]+\/refund$/.test(url) && method === 'POST') {
      payload = { id: 'T-100', status: 'refunded', statusLabel: '已退票' };
    } else {
      status = 404;
      payload = { error: '未找到' };
    }
    return Promise.resolve({
      ok: status >= 200 && status < 300,
      status,
      json() {
        return Promise.resolve(payload);
      }
    });
  };
}

function createSandbox(options) {
  const opts = options || {};
  const ids = [
    'show-list', 'matinee', 'evening', 'seat-map', 'notice', 'total', 'name',
    'hold', 'buy', 'ticket', 'ticket-title', 'ticket-time', 'ticket-seats',
    'ticket-total', 'ticket-no', 'wallet', 'wallet-section', 'back', 'lookup',
    'find', 'orders-list', 'confirm-refund', 'film-title', 'film-meta', 'film-note'
  ];
  const nodes = {};
  ids.forEach((id) => {
    nodes[id] = makeNode('div', id);
  });
  const layout = makeNode('main');

  const calls = [];
  const fetchImpl = opts.fetch || defaultFetch(calls, opts.seatOverrides);

  const document = {
    readyState: 'complete',
    hidden: false,
    _listeners: {},
    getElementById(id) {
      if (nodes[id]) return nodes[id];
      const seen = new Set();
      const find = (node) => {
        if (!node || seen.has(node)) return null;
        seen.add(node);
        if (node.id === id) return node;
        const list = node.children || [];
        for (let i = 0; i < list.length; i += 1) {
          const hit = find(list[i]);
          if (hit) return hit;
        }
        return null;
      };
      const keys = Object.keys(nodes);
      for (let i = 0; i < keys.length; i += 1) {
        const hit = find(nodes[keys[i]]);
        if (hit) return hit;
      }
      return null;
    },
    querySelector(sel) {
      if (sel === '.layout') return layout;
      return null;
    },
    querySelectorAll(sel) {
      if (sel === '.show-btn') {
        return nodes['show-list'].children.filter((c) => c.className === 'show-btn');
      }
      if (sel === '.seat') {
        return nodes['seat-map'].children.filter((c) => c.className === 'seat');
      }
      if (sel === '.refund') {
        return nodes['orders-list'].children
          .reduce((acc, card) => acc.concat(card.children.filter((c) => c.className === 'refund')), []);
      }
      return [];
    },
    createElement(tag) {
      return makeNode(tag);
    },
    addEventListener(type, fn) {
      (document._listeners[type] = document._listeners[type] || []).push(fn);
    }
  };

  const sessionStorage = makeStorage();
  if (opts.session) {
    Object.keys(opts.session).forEach((k) => sessionStorage.setItem(k, opts.session[k]));
  }

  const timers = [];
  const sandbox = {
    document,
    sessionStorage,
    localStorage: makeStorage(),
    fetch: fetchImpl,
    console,
    Date,
    JSON,
    Math,
    Array,
    Object,
    Number,
    String,
    Boolean,
    Error,
    Promise,
    encodeURIComponent,
    setTimeout(fn, ms) {
      const t = setTimeout(fn, ms);
      timers.push(t);
      return t;
    },
    clearTimeout(t) {
      clearTimeout(t);
    },
    setInterval(fn, ms) {
      const t = setInterval(fn, ms);
      timers.push(t);
      return t;
    },
    clearInterval(t) {
      clearInterval(t);
    }
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  const context = vm.createContext(sandbox);
  vm.runInContext(APP_SRC, context, { filename: 'public/app.js' });

  return {
    sandbox,
    nodes,
    calls,
    sessionStorage,
    layout,
    cleanup() {
      if (sandbox.window.__lumenTest) {
        sandbox.window.__lumenTest.stopPolling();
        sandbox.window.__lumenTest.stopCountdown();
      }
      timers.forEach((t) => {
        clearTimeout(t);
        clearInterval(t);
      });
    }
  };
}

function flush() {
  return new Promise((r) => setTimeout(r, 40));
}

test('前端：初始化后动态渲染 12 个场次按钮，点击切换触发对应 seats 请求', async () => {
  const env = createSandbox();
  try {
    await flush();
    const list = env.nodes['show-list'];
    const buttons = list.children.filter((c) => c.className === 'show-btn');
    assert.strictEqual(buttons.length, 12);
    const ids = buttons.map((b) => b.getAttribute('data-show-id'));
    assert.ok(ids.includes('m1-d1-t1'));
    assert.ok(ids.includes('m1-d1-t2'));

    const before = env.calls.filter((c) => /\/seats$/.test(c.url)).length;
    const target = buttons.find((b) => b.getAttribute('data-show-id') === 'm2-d2-t2');
    target.dispatch('click');
    await flush();
    const after = env.calls.filter((c) => /\/seats$/.test(c.url));
    assert.ok(after.length > before);
    assert.ok(after.some((c) => c.url === '/api/shows/m2-d2-t2/seats'));
  } finally {
    env.cleanup();
  }
});

test('前端：A1 已售点击不选中并提示已售出', async () => {
  const env = createSandbox();
  try {
    await flush();
    const a1 = env.nodes['seat-map'].children.find((c) => c.id === 'seat-A1');
    assert.ok(a1);
    assert.strictEqual(a1.getAttribute('data-state'), 'sold');
    assert.strictEqual(a1.getAttribute('aria-disabled'), 'true');
    assert.notStrictEqual(a1.disabled, true);

    a1.dispatch('click');
    await flush();
    assert.strictEqual(a1.getAttribute('data-state'), 'sold');
    assert.match(env.nodes.notice.textContent, /已售出/);
    assert.strictEqual(env.nodes.total.textContent, '¥0');

    const a2 = env.nodes['seat-map'].children.find((c) => c.id === 'seat-A2');
    a2.dispatch('click');
    await flush();
    assert.strictEqual(a2.getAttribute('data-state'), 'selected');
    assert.strictEqual(env.nodes.total.textContent, '¥48');
  } finally {
    env.cleanup();
  }
});

test('前端：sessionStorage 未过期锁座可恢复，过期则清除', async () => {
  const future = new Date(Date.now() + 120000).toISOString();
  const saved = JSON.stringify({
    holdId: 'hold-restore',
    showId: 'm1-d1-t1',
    name: '恢复观众',
    seats: ['A2', 'C3'],
    expiresAt: future
  });
  const env = createSandbox({ session: { 'lumen-hold': saved } });
  try {
    await flush();
    assert.strictEqual(env.nodes.name.value, '恢复观众');
    assert.notStrictEqual(env.nodes.buy.style.display, 'none');
    assert.strictEqual(env.nodes.buy.disabled, false);
    const a2 = env.nodes['seat-map'].children.find((c) => c.id === 'seat-A2');
    assert.strictEqual(a2.getAttribute('data-state'), 'selected');
    assert.strictEqual(env.nodes.total.textContent, '¥116');
  } finally {
    env.cleanup();
  }

  const past = new Date(Date.now() - 60000).toISOString();
  const expired = JSON.stringify({
    holdId: 'hold-old',
    showId: 'm1-d1-t1',
    name: '过期观众',
    seats: ['A2'],
    expiresAt: past
  });
  const env2 = createSandbox({ session: { 'lumen-hold': expired } });
  try {
    await flush();
    assert.strictEqual(env2.sessionStorage.getItem('lumen-hold'), null);
    assert.strictEqual(env2.nodes.buy.style.display, 'none');
    const a2 = env2.nodes['seat-map'].children.find((c) => c.id === 'seat-A2');
    assert.strictEqual(a2.getAttribute('data-state'), 'free');
  } finally {
    env2.cleanup();
  }
});

test('前端：setBusy 期间重复点击 #hold/#buy/#confirm-refund 不发出第二次请求', async () => {
  const calls = [];
  let resolveHold = null;
  const baseFetch = defaultFetch(calls);
  const fetchImpl = function (url, init) {
    const method = (init && init.method) || 'GET';
    if (url === '/api/holds' && method === 'POST') {
      calls.push({ url, init });
      return new Promise((resolve) => {
        resolveHold = () =>
          resolve({
            ok: true,
            status: 200,
            json: () =>
              Promise.resolve({
                holdId: 'hold-busy',
                amount: 48,
                expiresAt: new Date(Date.now() + 180000).toISOString(),
                showId: 'm1-d1-t1',
                name: '忙碌观众',
                seats: ['A2']
              })
          });
      });
    }
    return baseFetch(url, init);
  };

  const env = createSandbox({ fetch: fetchImpl });
  try {
    await flush();
    env.nodes.name.value = '忙碌观众';
    const a2 = env.nodes['seat-map'].children.find((c) => c.id === 'seat-A2');
    a2.dispatch('click');
    await flush();

    env.nodes.hold.dispatch('click');
    await flush();
    const holdCalls = () => calls.filter((c) => c.url === '/api/holds').length;
    assert.strictEqual(holdCalls(), 1);
    assert.strictEqual(env.nodes.hold.disabled, true);
    assert.strictEqual(env.nodes.find.disabled, true);
    assert.strictEqual(env.nodes['confirm-refund'].disabled, true);
    assert.strictEqual(a2.disabled, true);

    env.nodes.hold.dispatch('click');
    env.nodes.buy.dispatch('click');
    env.nodes['confirm-refund'].dispatch('click');
    await flush();
    assert.strictEqual(holdCalls(), 1);
    assert.strictEqual(calls.filter((c) => c.url === '/api/orders').length, 0);

    resolveHold();
    await flush();
    assert.strictEqual(env.nodes.hold.disabled, false);
    assert.strictEqual(env.nodes.buy.disabled, false);
  } finally {
    env.cleanup();
  }
});
