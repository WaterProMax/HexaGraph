'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');

const ROOT = path.resolve(__dirname, '..');

function get(port, requestPath) {
  return new Promise((resolve, reject) => {
    const req = http.request(
      { host: '127.0.0.1', port, path: requestPath, method: 'GET' },
      (res) => {
        const chunks = [];
        res.on('data', (chunk) => chunks.push(chunk));
        res.on('end', () => {
          resolve({ statusCode: res.statusCode, body: Buffer.concat(chunks).toString('utf8') });
        });
      },
    );
    req.on('error', reject);
    req.end();
  });
}

test('package.json exists, parses, and defines start/dev scripts', () => {
  const pkgPath = path.join(ROOT, 'package.json');
  assert.ok(fs.existsSync(pkgPath), 'package.json should exist');

  const raw = fs.readFileSync(pkgPath, 'utf8');
  const pkg = JSON.parse(raw);

  assert.ok(pkg.scripts, 'package.json should define scripts');
  assert.strictEqual(pkg.scripts.start, 'node server.js');
  assert.strictEqual(pkg.scripts.dev, 'node server.js');
});

test('server.js exists', () => {
  assert.ok(fs.existsSync(path.join(ROOT, 'server.js')), 'server.js should exist');
});

test('GET /health returns 200 on a temporary port', async () => {
  const { createServer } = require('../server.js');
  assert.strictEqual(typeof createServer, 'function', 'server.js should export createServer');

  const server = createServer();
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });

  try {
    const { port } = server.address();
    const res = await get(port, '/health');
    assert.strictEqual(res.statusCode, 200);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test('unknown paths return 404', async () => {
  const { createServer } = require('../server.js');
  const server = createServer();
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });

  try {
    const { port } = server.address();
    const res = await get(port, '/definitely-not-a-route');
    assert.strictEqual(res.statusCode, 404);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
