'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { BookmarkStore, createStore } = require('../src/store.js');

function tmpDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'bookmarks-store-'));
}

function sampleBookmarks() {
  return [
    { id: '1', title: 'Node.js', url: 'https://nodejs.org' },
    { id: '2', title: 'MDN', url: 'https://developer.mozilla.org' },
  ];
}

test('missing file is read as an empty collection', async () => {
  const dir = tmpDir();
  const store = createStore({ filePath: path.join(dir, 'nested', 'bookmarks.json') });

  const bookmarks = await store.read();
  assert.deepStrictEqual(bookmarks, []);
});

test('write creates the data directory and file, then read returns the same set', async () => {
  const dir = tmpDir();
  const filePath = path.join(dir, 'data', 'bookmarks.json');
  const store = createStore({ filePath });

  const input = sampleBookmarks();
  const written = await store.write(input);
  assert.deepStrictEqual(written, input);

  assert.ok(fs.existsSync(filePath), 'bookmarks.json should be created');
  assert.ok(fs.statSync(path.join(dir, 'data')).isDirectory(), 'data dir should exist');

  const reread = await store.read();
  assert.deepStrictEqual(reread, input);
});

test('a fresh store instance reads what a previous instance wrote (restart)', async () => {
  const dir = tmpDir();
  const filePath = path.join(dir, 'data', 'bookmarks.json');

  const first = createStore({ filePath });
  await first.write(sampleBookmarks());

  const second = createStore({ filePath });
  assert.deepStrictEqual(await second.read(), sampleBookmarks());
});

test('write replaces the whole collection', async () => {
  const dir = tmpDir();
  const store = createStore({ filePath: path.join(dir, 'data', 'bookmarks.json') });

  await store.write(sampleBookmarks());
  const replacement = [{ id: '3', title: 'Only', url: 'https://example.com' }];
  await store.write(replacement);

  assert.deepStrictEqual(await store.read(), replacement);
});

test('concurrent writes are serialized and the last call wins', async () => {
  const dir = tmpDir();
  const store = createStore({ filePath: path.join(dir, 'data', 'bookmarks.json') });

  const a = [{ id: 'a', title: 'A', url: 'https://a.example' }];
  const b = [{ id: 'b', title: 'B', url: 'https://b.example' }];
  const c = [{ id: 'c', title: 'C', url: 'https://c.example' }];

  const results = await Promise.all([store.write(a), store.write(b), store.write(c)]);
  assert.deepStrictEqual(results, [a, b, c]);

  assert.deepStrictEqual(await store.read(), c);
});

test('write snapshots the input so later caller mutation does not leak', async () => {
  const dir = tmpDir();
  const store = createStore({ filePath: path.join(dir, 'data', 'bookmarks.json') });

  const input = sampleBookmarks();
  const pending = store.write(input);
  input.push({ id: '9', title: 'Late', url: 'https://late.example' });
  await pending;

  assert.deepStrictEqual(await store.read(), sampleBookmarks());
});

test('write rejects non-array input', async () => {
  const dir = tmpDir();
  const store = createStore({ filePath: path.join(dir, 'data', 'bookmarks.json') });

  await assert.rejects(() => store.write({ not: 'an array' }), TypeError);
});

test('BookmarkStore can be constructed directly and readSync mirrors read', async () => {
  const dir = tmpDir();
  const filePath = path.join(dir, 'data', 'bookmarks.json');
  const store = new BookmarkStore({ filePath });

  assert.deepStrictEqual(store.readSync(), []);
  await store.write(sampleBookmarks());
  assert.deepStrictEqual(store.readSync(), sampleBookmarks());
});
