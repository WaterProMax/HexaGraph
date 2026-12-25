'use strict';

const { test } = require('node:test');
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const os = require('os');
const { spawn } = require('child_process');
const net = require('net');
const http = require('http');

// ── helpers ──

function startServer(dataDir) {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.listen(0, '127.0.0.1', () => {
      const port = server.address().port;
      server.close();

      const serverProcess = spawn('node', [path.join(__dirname, '..', 'server.js')], {
        env: { ...process.env, HEXAGRAPH_DATA_DIR: dataDir, PORT: String(port), HOST: '127.0.0.1' },
        cwd: path.join(__dirname, '..'),
        stdio: ['ignore', 'pipe', 'pipe']
      });

      let settled = false;
      const timeout = setTimeout(() => {
        if (!settled) { settled = true; serverProcess.kill(); reject(new Error('Server startup timeout')); }
      }, 10000);

      serverProcess.stdout.on('data', (data) => {
        const text = data.toString();
        if (text.includes(`服务器运行在 http://127.0.0.1:${port}`)) {
          if (!settled) { settled = true; clearTimeout(timeout); resolve({ process: serverProcess, port }); }
        }
      });

      serverProcess.on('error', (err) => {
        if (!settled) { settled = true; clearTimeout(timeout); reject(err); }
      });

      serverProcess.stderr.on('data', (d) => {
        // collect stderr for diagnostics
      });
    });
  });
}

function stopServer(serverProcess) {
  try { serverProcess.kill('SIGTERM'); } catch (_) { /* ignore */ }
}

function req(port, method, urlPath, body) {
  return new Promise((resolve, reject) => {
    const opts = {
      hostname: '127.0.0.1', port, path: urlPath, method,
      headers: {}
    };
    if (body !== undefined) {
      const s = JSON.stringify(body);
      opts.headers['Content-Type'] = 'application/json';
      opts.headers['Content-Length'] = Buffer.byteLength(s);
    }
    const r = http.request(opts, (res) => {
      const chunks = [];
      res.on('data', c => chunks.push(c));
      res.on('end', () => {
        const raw = Buffer.concat(chunks).toString();
        let parsed;
        try { parsed = JSON.parse(raw); } catch (_) { parsed = raw; }
        resolve({ status: res.statusCode, headers: res.headers, body: parsed });
      });
    });
    r.on('error', reject);
    if (body !== undefined) r.write(JSON.stringify(body));
    r.end();
  });
}

// ── integration test ──

test('端到端集成测试', async (t) => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'prism-int-'));
  const { process: serverProcess, port } = await startServer(tmp);

  try {
    // (a) GET /health -> 200
    let r = await req(port, 'GET', '/health');
    assert.strictEqual(r.status, 200);
    assert.strictEqual(r.body.status, 'OK');

    // (b) GET / -> 200 HTML with required selectors
    r = await req(port, 'GET', '/');
    assert.strictEqual(r.status, 200);
    assert.ok(typeof r.body === 'string', 'GET / 应返回 HTML 字符串');
    const html = r.body;
    // Required selectors from task card
    const requiredSelectors = [
      '<canvas', '#level', '#moves', '#result', '#hint', '#undo',
      '#reset', '#pause', '#map', '#best', '#stars', '#saved'
    ];
    for (const sel of requiredSelectors) {
      if (sel.startsWith('<')) {
        assert.ok(html.includes(sel), `HTML 应包含 ${sel}`);
      } else {
        assert.ok(html.includes(`id="${sel.slice(1)}"`), `HTML 应包含 ${sel}`);
      }
    }
    // piece buttons / rotatable piece mount point
    assert.ok(html.includes('piece-layer') || html.includes('pieces'), 'HTML 应包含 piece 挂载点');

    // (c) GET /api/levels -> 200, array length 12
    r = await req(port, 'GET', '/api/levels');
    assert.strictEqual(r.status, 200);
    assert.ok(Array.isArray(r.body));
    assert.strictEqual(r.body.length, 12);

    // (d) GET /api/save initial state
    r = await req(port, 'GET', '/api/save');
    assert.strictEqual(r.status, 200);
    assert.strictEqual(r.body.currentLevel, 1);
    assert.deepStrictEqual(r.body.unlocked, [1]);

    // PUT /api/save valid payload
    r = await req(port, 'PUT', '/api/save', {
      bestMoves: {},
      stars: {},
      history: [],
      currentLevel: 1,
      unlocked: [1]
    });
    assert.strictEqual(r.status, 200);
    assert.strictEqual(r.body.ok, true);

    // (e) POST /api/complete level 1 with solution
    r = await req(port, 'POST', '/api/complete', {
      levelId: 1,
      history: [{ row: 3, col: 2 }, { row: 1, col: 2 }]
    });
    assert.strictEqual(r.status, 200);
    assert.strictEqual(r.body.solved, true);
    assert.strictEqual(r.body.stars, 3);
    assert.strictEqual(r.body.moves, 2);

    // Repeat same request: still 200, idempotent
    r = await req(port, 'POST', '/api/complete', {
      levelId: 1,
      history: [{ row: 3, col: 2 }, { row: 1, col: 2 }]
    });
    assert.strictEqual(r.status, 200);
    assert.strictEqual(r.body.solved, true);
    assert.strictEqual(r.body.stars, 3);
    assert.strictEqual(r.body.moves, 2);

    // POST level 2 (not yet unlocked) -> 400
    r = await req(port, 'POST', '/api/complete', {
      levelId: 2,
      history: [{ row: 1, col: 2 }]
    });
    assert.strictEqual(r.status, 400);
    assert.ok(r.body.error, '跳关应返回 error');

    // POST illegal coordinates -> 400
    r = await req(port, 'POST', '/api/complete', {
      levelId: 1,
      history: [{ row: 99, col: 99 }]
    });
    assert.strictEqual(r.status, 400);
    assert.ok(r.body.error, '非法坐标应返回 error');

    // POST unsolved history -> 400
    r = await req(port, 'POST', '/api/complete', {
      levelId: 1,
      history: [{ row: 3, col: 2 }]
    });
    assert.strictEqual(r.status, 400);
    assert.ok(r.body.error, '未通关应返回 error');

  } finally {
    stopServer(serverProcess);
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});