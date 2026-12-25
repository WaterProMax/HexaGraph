'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');

const ROOT = path.resolve(__dirname, '..');

function randomPort() {
  return 35000 + Math.floor(Math.random() * 10000);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function startServer(tmpDir, port) {
  const child = spawn(process.execPath, ['server.js'], {
    cwd: ROOT,
    env: { ...process.env, HOST: '127.0.0.1', PORT: String(port), HEXAGRAPH_DATA_DIR: tmpDir },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.resume();
  child.stderr.resume();
  return child;
}

async function waitForHealth(port) {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    try {
      const res = await fetch('http://127.0.0.1:' + port + '/health');
      if (res.status === 200) return true;
    } catch (err) {
      // not ready yet
    }
    await sleep(100);
  }
  return false;
}

function stopServer(child) {
  return new Promise((resolve) => {
    if (!child || child.exitCode !== null || child.signalCode) return resolve();
    const timer = setTimeout(() => {
      try { child.kill('SIGKILL'); } catch (err) { /* ignore */ }
      resolve();
    }, 3000);
    child.once('exit', () => {
      clearTimeout(timer);
      resolve();
    });
    try { child.kill('SIGTERM'); } catch (err) { /* ignore */ }
  });
}

async function req(port, method, urlPath, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const res = await fetch('http://127.0.0.1:' + port + urlPath, options);
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch (err) { json = null; }
  return { status: res.status, text, json, headers: res.headers };
}

test('HTTP 服务与页面可见契约', async (t) => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ember-http-'));
  let child = null;
  let port = randomPort();

  try {
    child = startServer(tmpDir, port);
    const healthy = await waitForHealth(port);
    assert.ok(healthy, '服务应在 5 秒内就绪');

    await t.test('/health 返回 200 OK', async () => {
      const res = await req(port, 'GET', '/health');
      assert.strictEqual(res.status, 200);
      assert.strictEqual(res.json.status, 'OK');
    });

    await t.test('根页面包含全部必需元素与脚本', async () => {
      const res = await req(port, 'GET', '/');
      assert.strictEqual(res.status, 200);
      assert.match(res.headers.get('content-type') || '', /text\/html/);
      const ids = ['code', 'grams', 'reserve', 'notice', 'water', 'natural', 'finished', 'cost', 'stock', 'receipt', 'amount', 'receive', 'production'];
      for (const id of ids) {
        assert.ok(res.text.includes('id="' + id + '"'), '页面应包含 #' + id);
      }
      assert.ok(res.text.includes('/public/app.js'), '页面应引用 /public/app.js');
      assert.ok(res.text.includes('/public/style.css'), '页面应引用 /public/style.css');
    });

    await t.test('静态资源与数据目录不可访问', async () => {
      const css = await req(port, 'GET', '/public/style.css');
      assert.strictEqual(css.status, 200);
      assert.match(css.headers.get('content-type') || '', /text\/css/);
      const js = await req(port, 'GET', '/public/app.js');
      assert.strictEqual(js.status, 200);
      assert.match(js.headers.get('content-type') || '', /javascript/);
      const traversal = await req(port, 'GET', '/public/../data/stock.json');
      assert.notStrictEqual(traversal.status, 200);
      const dataDir = await req(port, 'GET', '/data/stock.json');
      assert.notStrictEqual(dataDir.status, 200);
    });

    await t.test('初始状态 W=6000 N=4000', async () => {
      const res = await req(port, 'GET', '/api/state');
      assert.strictEqual(res.status, 200);
      const items = res.json.stock.items;
      const w = items.find((i) => i.bean === 'W');
      const n = items.find((i) => i.bean === 'N');
      assert.strictEqual(w.available, 6000);
      assert.strictEqual(n.available, 4000);
      assert.strictEqual(res.json.finishedTotal, 0);
    });

    await t.test('开单 B01 2000g 后 water=4800 natural=3200', async () => {
      const res = await req(port, 'POST', '/api/batches', { code: 'B01', grams: 2000 });
      assert.strictEqual(res.status, 201);
      assert.strictEqual(res.json.code, 'B01');
      assert.strictEqual(res.json.status, '待烘焙');
      const state = await req(port, 'GET', '/api/state');
      const w = state.json.stock.items.find((i) => i.bean === 'W');
      const n = state.json.stock.items.find((i) => i.bean === 'N');
      assert.strictEqual(w.available, 4800);
      assert.strictEqual(n.available, 3200);
      assert.strictEqual(state.json.batches.length, 1);
    });

    await t.test('B02 9000g 返回 409 且批次数仍为 1', async () => {
      const res = await req(port, 'POST', '/api/batches', { code: 'B02', grams: 9000 });
      assert.strictEqual(res.status, 409);
      assert.ok(res.json.error.includes('原料不足'), '错误信息应包含原料不足');
      const state = await req(port, 'GET', '/api/state');
      assert.strictEqual(state.json.batches.length, 1);
    });

    await t.test('取消 B01 后库存恢复', async () => {
      const res = await req(port, 'POST', '/api/batches/B01/cancel');
      assert.strictEqual(res.status, 200);
      assert.strictEqual(res.json.status, '已取消');
      const state = await req(port, 'GET', '/api/state');
      const w = state.json.stock.items.find((i) => i.bean === 'W');
      const n = state.json.stock.items.find((i) => i.bean === 'N');
      assert.strictEqual(w.available, 6000);
      assert.strictEqual(n.available, 4000);
    });

    await t.test('B03 开单并开炉后状态烘焙中', async () => {
      const created = await req(port, 'POST', '/api/batches', { code: 'B03', grams: 2000 });
      assert.strictEqual(created.status, 201);
      const started = await req(port, 'POST', '/api/batches/B03/start');
      assert.strictEqual(started.status, 200);
      assert.strictEqual(started.json.status, '烘焙中');
      const state = await req(port, 'GET', '/api/state');
      const w = state.json.stock.items.find((i) => i.bean === 'W');
      assert.strictEqual(w.available, 4800);
    });

    await t.test('finish 2100 返回 400 含成品重量无效', async () => {
      const res = await req(port, 'POST', '/api/batches/B03/finish', { yieldGrams: 2100 });
      assert.strictEqual(res.status, 400);
      assert.ok(res.json.error.includes('成品重量无效'));
    });

    await t.test('finish 1600 后损耗与单位成本正确', async () => {
      const res = await req(port, 'POST', '/api/batches/B03/finish', { yieldGrams: 1600 });
      assert.strictEqual(res.status, 200);
      assert.strictEqual(res.json.lossRate, 20);
      assert.strictEqual(res.json.unitCost, 120);
      assert.strictEqual(res.json.batch.status, '已完成');
      assert.strictEqual(res.json.batch.yieldGrams, 1600);
      const state = await req(port, 'GET', '/api/state');
      assert.strictEqual(state.json.finishedTotal, 1600);
    });

    await t.test('补货 R01 500g 后 water=5300，重复单号 409', async () => {
      const res = await req(port, 'POST', '/api/receipts', { receiptNo: 'R01', grams: 500 });
      assert.strictEqual(res.status, 200);
      const state = await req(port, 'GET', '/api/state');
      const w = state.json.stock.items.find((i) => i.bean === 'W');
      assert.strictEqual(w.available, 5300);

      const dup = await req(port, 'POST', '/api/receipts', { receiptNo: 'R01', grams: 500 });
      assert.strictEqual(dup.status, 409);
      assert.ok(dup.json.error.includes('来货单号重复'));
    });

    await t.test('未知路由 404 与非法 JSON 400', async () => {
      const missing = await req(port, 'GET', '/api/nope');
      assert.strictEqual(missing.status, 404);
      assert.ok(missing.json && missing.json.error);
      const bad = await fetch('http://127.0.0.1:' + port + '/api/quote', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{bad json',
      });
      assert.strictEqual(bad.status, 400);
      await bad.text();
    });

    await t.test('重启后数据持久化', async () => {
      await stopServer(child);
      child = null;
      port = randomPort();
      child = startServer(tmpDir, port);
      const healthy = await waitForHealth(port);
      assert.ok(healthy, '重启后服务应就绪');
      const state = await req(port, 'GET', '/api/state');
      assert.strictEqual(state.status, 200);
      const w = state.json.stock.items.find((i) => i.bean === 'W');
      const n = state.json.stock.items.find((i) => i.bean === 'N');
      assert.strictEqual(w.available, 5300);
      assert.strictEqual(n.available, 3200);
      assert.strictEqual(state.json.finishedTotal, 1600);
      const b01 = state.json.batches.find((b) => b.code === 'B01');
      const b03 = state.json.batches.find((b) => b.code === 'B03');
      assert.strictEqual(b01.status, '已取消');
      assert.strictEqual(b03.status, '已完成');
    });
  } finally {
    await stopServer(child);
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
