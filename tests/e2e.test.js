'use strict';

/**
 * End-to-end acceptance test (F4 / M4).
 *
 * Boots the real HTTP server (server.js) against an isolated data directory,
 * then walks the full user journey over real HTTP:
 *   1. add two bookmarks (Example + MDN)
 *   2. search "MDN" and confirm only MDN is returned
 *   3. delete MDN
 *   4. restart the server on the same data directory and confirm only
 *      "Example" survives
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');

const { createServer } = require('../server.js');
const { createStore } = require('../src/store.js');

/** Create an isolated data directory + store for one scenario. */
function isolatedStore() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bookmarks-e2e-'));
  const filePath = path.join(dir, 'data', 'bookmarks.json');
  return { dir, filePath, store: createStore({ filePath }) };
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

async function listen(server) {
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  return server.address().port;
}

async function close(server) {
  await new Promise((resolve) => server.close(resolve));
}

test('e2e: add two, search MDN, delete MDN, restart keeps only Example', async () => {
  const { dir, filePath, store } = isolatedStore();

  try {
    // ---- Phase 1: first server instance on the isolated data dir ----
    const first = createServer({ store });
    const port = await listen(first);

    let exampleId;
    let mdnId;

    try {
      // The isolated data dir starts empty.
      const initial = await request(port, 'GET', '/api/bookmarks');
      assert.strictEqual(initial.statusCode, 200);
      assert.deepStrictEqual(initial.json, []);

      // Add bookmark #1: Example.
      const example = await request(port, 'POST', '/api/bookmarks', {
        title: 'Example',
        url: 'https://example.com',
      });
      assert.strictEqual(example.statusCode, 201);
      assert.ok(example.json && example.json.id, 'Example should get an id');
      assert.strictEqual(example.json.title, 'Example');
      assert.strictEqual(example.json.url, 'https://example.com');
      exampleId = example.json.id;

      // Add bookmark #2: MDN.
      const mdn = await request(port, 'POST', '/api/bookmarks', {
        title: 'MDN',
        url: 'https://developer.mozilla.org',
      });
      assert.strictEqual(mdn.statusCode, 201);
      assert.ok(mdn.json && mdn.json.id, 'MDN should get an id');
      assert.strictEqual(mdn.json.title, 'MDN');
      assert.strictEqual(mdn.json.url, 'https://developer.mozilla.org');
      mdnId = mdn.json.id;

      assert.notStrictEqual(exampleId, mdnId, 'ids must be unique');

      // Both are listed.
      const listed = await request(port, 'GET', '/api/bookmarks');
      assert.strictEqual(listed.statusCode, 200);
      assert.deepStrictEqual(
        listed.json.map((b) => b.title),
        ['Example', 'MDN'],
      );

      // Search "MDN" filters down to the MDN bookmark only.
      const searched = await request(port, 'GET', '/api/bookmarks?q=MDN');
      assert.strictEqual(searched.statusCode, 200);
      assert.strictEqual(searched.json.length, 1);
      assert.strictEqual(searched.json[0].title, 'MDN');
      assert.strictEqual(searched.json[0].id, mdnId);

      // A search that matches nothing returns an empty list.
      const noMatch = await request(port, 'GET', '/api/bookmarks?q=zzz-no-match');
      assert.strictEqual(noMatch.statusCode, 200);
      assert.deepStrictEqual(noMatch.json, []);

      // Delete MDN.
      const removed = await request(port, 'DELETE', `/api/bookmarks/${mdnId}`);
      assert.strictEqual(removed.statusCode, 200);
      assert.strictEqual(removed.json.id, mdnId);

      // Only Example remains in the running instance.
      const afterDelete = await request(port, 'GET', '/api/bookmarks');
      assert.strictEqual(afterDelete.statusCode, 200);
      assert.deepStrictEqual(
        afterDelete.json.map((b) => b.title),
        ['Example'],
      );
      assert.strictEqual(afterDelete.json[0].id, exampleId);
    } finally {
      await close(first);
    }

    // The deletion was persisted to the isolated data file.
    const onDisk = JSON.parse(fs.readFileSync(filePath, 'utf8'));
    assert.deepStrictEqual(
      onDisk.map((b) => b.title),
      ['Example'],
    );

    // ---- Phase 2: restart on the same data dir, fresh store instance ----
    const restarted = createServer({ store: createStore({ filePath }) });
    const restartedPort = await listen(restarted);
    try {
      const persisted = await request(restartedPort, 'GET', '/api/bookmarks');
      assert.strictEqual(persisted.statusCode, 200);
      assert.strictEqual(persisted.json.length, 1);
      assert.strictEqual(persisted.json[0].title, 'Example');
      assert.strictEqual(persisted.json[0].url, 'https://example.com');
      assert.strictEqual(persisted.json[0].id, exampleId);

      // MDN stays gone after the restart.
      const mdnSearch = await request(restartedPort, 'GET', '/api/bookmarks?q=MDN');
      assert.strictEqual(mdnSearch.statusCode, 200);
      assert.deepStrictEqual(mdnSearch.json, []);
    } finally {
      await close(restarted);
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
