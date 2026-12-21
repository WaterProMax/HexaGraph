'use strict';

const test = require('node:test');
const assert = require('node:assert');

const {
  ValidationError,
  STATUS_BAD_REQUEST,
  validateTitle,
  validateUrl,
  createBookmark,
  addBookmark,
  searchBookmarks,
  deleteBookmark,
} = require('../src/bookmarks.js');

test('validateTitle rejects blank titles with a 400 error', () => {
  for (const blank of ['', '   ', '\t\n', undefined, null, 42]) {
    assert.throws(
      () => validateTitle(blank),
      (err) => err instanceof ValidationError && err.status === STATUS_BAD_REQUEST,
      `expected blank title ${JSON.stringify(blank)} to be rejected`,
    );
  }
});

test('validateTitle trims and accepts a real title', () => {
  assert.strictEqual(validateTitle('  Node.js  '), 'Node.js');
});

test('validateUrl rejects javascript: and other non-http(s) schemes', () => {
  for (const bad of [
    'javascript:alert(1)',
    'ftp://example.com',
    'mailto:a@b.com',
    'not a url',
    '',
    '   ',
  ]) {
    assert.throws(
      () => validateUrl(bad),
      (err) => err instanceof ValidationError && err.status === STATUS_BAD_REQUEST,
      `expected url ${JSON.stringify(bad)} to be rejected`,
    );
  }
});

test('validateUrl accepts http and https urls', () => {
  assert.strictEqual(validateUrl('https://example.com'), 'https://example.com');
  assert.strictEqual(validateUrl('http://example.com/path?q=1'), 'http://example.com/path?q=1');
});

test('createBookmark produces a stable id, title and url', () => {
  const bookmark = createBookmark({ title: '  MDN ', url: ' https://developer.mozilla.org ' });
  assert.strictEqual(bookmark.title, 'MDN');
  assert.strictEqual(bookmark.url, 'https://developer.mozilla.org');
  assert.strictEqual(typeof bookmark.id, 'string');
  assert.ok(bookmark.id.length > 0);

  const other = createBookmark({ title: 'MDN', url: 'https://developer.mozilla.org' });
  assert.notStrictEqual(bookmark.id, other.id, 'ids should be unique');
});

test('createBookmark rejects invalid input with 400 semantics', () => {
  assert.throws(
    () => createBookmark({ title: '   ', url: 'https://example.com' }),
    (err) => err.status === STATUS_BAD_REQUEST,
  );
  assert.throws(
    () => createBookmark({ title: 'X', url: 'javascript:alert(1)' }),
    (err) => err.status === STATUS_BAD_REQUEST,
  );
});

test('addBookmark appends without mutating the original collection', () => {
  const original = [{ id: 'a', title: 'A', url: 'https://a.example' }];
  const { bookmark, bookmarks } = addBookmark(original, {
    title: 'B',
    url: 'https://b.example',
  });

  assert.strictEqual(original.length, 1, 'original must not be mutated');
  assert.strictEqual(bookmarks.length, 2);
  assert.deepStrictEqual(bookmarks[1], bookmark);
  assert.strictEqual(bookmark.title, 'B');
});

test('addBookmark rejects blank title and javascript: url', () => {
  assert.throws(
    () => addBookmark([], { title: '  ', url: 'https://example.com' }),
    (err) => err.status === STATUS_BAD_REQUEST,
  );
  assert.throws(
    () => addBookmark([], { title: 'X', url: 'javascript:alert(1)' }),
    (err) => err.status === STATUS_BAD_REQUEST,
  );
});

test('searchBookmarks matches title substrings case-insensitively', () => {
  const list = [
    { id: '1', title: 'Node.js', url: 'https://nodejs.org' },
    { id: '2', title: 'MDN Web Docs', url: 'https://developer.mozilla.org' },
    { id: '3', title: 'node weekly', url: 'https://nodeweekly.com' },
  ];

  assert.deepStrictEqual(
    searchBookmarks(list, 'node').map((b) => b.id),
    ['1', '3'],
  );
  assert.deepStrictEqual(
    searchBookmarks(list, 'DOCS').map((b) => b.id),
    ['2'],
  );
  assert.deepStrictEqual(searchBookmarks(list, 'missing'), []);
});

test('searchBookmarks returns all bookmarks for a blank keyword', () => {
  const list = [
    { id: '1', title: 'A', url: 'https://a.example' },
    { id: '2', title: 'B', url: 'https://b.example' },
  ];
  assert.deepStrictEqual(searchBookmarks(list, ''), list);
  assert.deepStrictEqual(searchBookmarks(list, '   '), list);
  assert.deepStrictEqual(searchBookmarks(list, undefined), list);
});

test('deleteBookmark removes by id and reports the removed entry', () => {
  const list = [
    { id: '1', title: 'A', url: 'https://a.example' },
    { id: '2', title: 'B', url: 'https://b.example' },
  ];

  const { removed, bookmarks } = deleteBookmark(list, '1');
  assert.deepStrictEqual(removed, { id: '1', title: 'A', url: 'https://a.example' });
  assert.deepStrictEqual(bookmarks.map((b) => b.id), ['2']);
  assert.strictEqual(list.length, 2, 'original must not be mutated');
});

test('deleteBookmark returns null when the id is unknown', () => {
  const list = [{ id: '1', title: 'A', url: 'https://a.example' }];
  const { removed, bookmarks } = deleteBookmark(list, 'nope');
  assert.strictEqual(removed, null);
  assert.deepStrictEqual(bookmarks, list);
});
