'use strict';

// 自包含冒烟测试：验证 node:test 在本地（断网）可执行。
// 不引入任何第三方依赖，也不发起任何网络请求。
const test = require('node:test');
const assert = require('node:assert');

test('node:test 在本地可执行', () => {
  assert.strictEqual(typeof test, 'function');
  assert.ok(true);
});

test('基础断言能力可用', () => {
  const value = [1, 2, 3].reduce((acc, n) => acc + n, 0);
  assert.strictEqual(value, 6);
  assert.deepStrictEqual({ a: 1 }, { a: 1 });
});