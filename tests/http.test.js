'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');

const { createServer } = require('../server.js');
const { createStore } = require('../src/store.js');

function tmpStore() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bookmarks-http-'));
  return createStore({ filePath: path.join(dir, 'data', 'bookmarks.json') });
}

function request(port, method, requestPath, body) {
  return new Promise((resolve, reject) => {
    const payload = body === undefined ? null : JSON.stringify(body);
    const headers = {};
    if (payload !== null) {
      headers['Content-Type'] = 'application/json';
      headers['Content-Length'] = Buffer.byteLength(payload);
    }
    const req = http.request(
      { host: '127.0.0.1', port, path: requestPath, method, headers },
      (res) => {
        const chunks = [];
        res.on('data', (chunk) => chunks.push(chunk));
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          let json;
          try {
            json = JSON.parse(text);
          } catch {
            json = undefined;
          }
          resolve({ statusCode: res.statusCode, headers: res.headers, body: text, json });
        });
      },
    );
    req.on('error', reject);
    if (payload !== null) req.write(payload);
    req.end();
  });
}

async function withServer(fn) {
  const store = tmpStore();
  const server = createServer({ store });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  try {
    const { port } = server.address();
    await fn(port, store);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
}

test('GET /health returns 200', async () => {
  await withServer(async (port) => {
    const res = await request(port, 'GET', '/health');
    assert.strictEqual(res.statusCode, 200);
  });
});

test('GET / serves the full HTML page with stable selectors', async () => {
  await withServer(async (port) => {
    const res = await request(port, 'GET', '/');
    assert.strictEqual(res.statusCode, 200);
    assert.match(res.headers['content-type'] || '', /text\/html/);

    const html = res.body;
    assert.match(html, /<!DOCTYPE html>/i);
    // Required element ids.
    assert.match(html, /id="title"/);
    assert.match(html, /id="url"/);
    assert.match(html, /id="add"/);
    assert.match(html, /id="search"/);
    // Required class names used by the rendered bookmark rows.
    assert.match(html, /['"]bookmark['"]/);
    assert.match(html, /['"]title['"]/);
    assert.match(html, /['"]delete['"]/);
    // The page loads all bookmarks on startup.
    assert.match(html, /\/api\/bookmarks/);
  });
});

test('API add, list and delete work end to end', async () => {
  await withServer(async (port) => {
    const empty = await request(port, 'GET', '/api/bookmarks');
    assert.strictEqual(empty.statusCode, 200);
    assert.deepStrictEqual(empty.json, []);

    const created = await request(port, 'POST', '/api/bookmarks', {
      title: 'Node.js',
      url: 'https://nodejs.org',
    });
    assert.strictEqual(created.statusCode, 201);
    assert.ok(created.json.id, 'created bookmark should have an id');
    assert.strictEqual(created.json.title, 'Node.js');
    assert.strictEqual(created.json.url, 'https://nodejs.org');

    const second = await request(port, 'POST', '/api/bookmarks', {
      title: 'MDN',
      url: 'https://developer.mozilla.org',
    });
    assert.strictEqual(second.statusCode, 201);

    const listed = await request(port, 'GET', '/api/bookmarks');
    assert.strictEqual(listed.statusCode, 200);
    assert.strictEqual(listed.json.length, 2);
    assert.deepStrictEqual(
      listed.json.map((b) => b.title),
      ['Node.js', 'MDN'],
    );

    const searched = await request(port, 'GET', '/api/bookmarks?q=mdn');
    assert.strictEqual(searched.statusCode, 200);
    assert.strictEqual(searched.json.length, 1);
    assert.strictEqual(searched.json[0].title, 'MDN');

    const removed = await request(port, 'DELETE', `/api/bookmarks/${created.json.id}`);
    assert.strictEqual(removed.statusCode, 200);
    assert.strictEqual(removed.json.id, created.json.id);

    const afterDelete = await request(port, 'GET', '/api/bookmarks');
    assert.strictEqual(afterDelete.json.length, 1);
    assert.strictEqual(afterDelete.json[0].title, 'MDN');
  });
});

test('API rejects invalid input with 400', async () => {
  await withServer(async (port) => {
    const blankTitle = await request(port, 'POST', '/api/bookmarks', {
      title: '   ',
      url: 'https://example.com',
    });
    assert.strictEqual(blankTitle.statusCode, 400);

    const badUrl = await request(port, 'POST', '/api/bookmarks', {
      title: 'Bad',
      url: 'javascript:alert(1)',
    });
    assert.strictEqual(badUrl.statusCode, 400);

    const listed = await request(port, 'GET', '/api/bookmarks');
    assert.deepStrictEqual(listed.json, []);
  });
});

test('bookmarks persist across server restarts', async () => {
  const store = tmpStore();
  const first = createServer({ store });
  await new Promise((resolve, reject) => {
    first.once('error', reject);
    first.listen(0, '127.0.0.1', resolve);
  });
  try {
    const { port } = first.address();
    const created = await request(port, 'POST', '/api/bookmarks', {
      title: 'Persisted',
      url: 'https://example.com',
    });
    assert.strictEqual(created.statusCode, 201);
  } finally {
    await new Promise((resolve) => first.close(resolve));
  }

  const second = createServer({ store });
  await new Promise((resolve, reject) => {
    second.once('error', reject);
    second.listen(0, '127.0.0.1', resolve);
  });
  try {
    const { port } = second.address();
    const listed = await request(port, 'GET', '/api/bookmarks');
    assert.strictEqual(listed.json.length, 1);
    assert.strictEqual(listed.json[0].title, 'Persisted');
  } finally {
    await new Promise((resolve) => second.close(resolve));
  }
});

test('unknown paths still return 404', async () => {
  await withServer(async (port) => {
    const res = await request(port, 'GET', '/definitely-not-a-route');
    assert.strictEqual(res.statusCode, 404);
  });
});
