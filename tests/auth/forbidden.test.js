'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { forbiddenResponse } = require('../../src/auth/forbidden.js');

test('forbiddenResponse 返回统一的 403 forbidden 结构', () => {
  const res = forbiddenResponse();
  assert.strictEqual(res.status, 403);
  assert.strictEqual(res.error, 'forbidden');
});

test('forbiddenResponse 每次返回独立对象且结构固定', () => {
  const a = forbiddenResponse();
  const b = forbiddenResponse();
  assert.notStrictEqual(a, b);
  assert.deepStrictEqual(a, { status: 403, error: 'forbidden' });
  assert.deepStrictEqual(Object.keys(a).sort(), ['error', 'status']);
});
