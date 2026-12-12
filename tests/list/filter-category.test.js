'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { filterByCategory } = require('../../src/list/filterCategory.js');

/** 构造一条最小记录（字段名与 D1 记录模型一致） */
function rec(id, categoryId, extra) {
  return Object.assign(
    {
      id,
      date: '2024-05-15',
      type: 'expense',
      amount_cents: 100,
      category_id: categoryId,
      note: ''
    },
    extra
  );
}

test('命中：只返回指定分类的记录，条数与分类均匹配', () => {
  const records = [
    rec('a', 'food'),
    rec('b', 'transport'),
    rec('c', 'food'),
    rec('d', 'shopping')
  ];

  const result = filterByCategory(records, 'food');

  assert.ok(Array.isArray(result));
  assert.strictEqual(result.length, 2);
  assert.deepStrictEqual(result.map((r) => r.id), ['a', 'c']);
  assert.ok(
    result.every((r) => r.category_id === 'food'),
    '结果中每条记录的分类都必须匹配'
  );
});

test('命中：不返回其它分类的记录', () => {
  const records = [rec('a', 'food'), rec('b', 'transport')];
  const result = filterByCategory(records, 'transport');
  assert.deepStrictEqual(result.map((r) => r.id), ['b']);
  assert.ok(result.every((r) => r.category_id !== 'food'));
});

test('无命中：返回空数组', () => {
  const records = [rec('a', 'food'), rec('b', 'transport')];
  const result = filterByCategory(records, 'shopping');
  assert.ok(Array.isArray(result));
  assert.strictEqual(result.length, 0);
});

test('无命中：空记录数组返回空数组', () => {
  assert.deepStrictEqual(filterByCategory([], 'food'), []);
});

test('空条件：category_id 为空时原样返回入参', () => {
  const records = [rec('a', 'food'), rec('b', 'transport')];
  for (const empty of [undefined, null, '', '   ']) {
    const result = filterByCategory(records, empty);
    assert.strictEqual(result, records, '空条件必须原样返回入参数组');
    assert.strictEqual(result.length, 2);
  }
});

test('空条件：省略第二个参数时原样返回入参', () => {
  const records = [rec('a', 'food')];
  assert.strictEqual(filterByCategory(records), records);
});

test('不修改入参数组与记录对象，且返回新数组', () => {
  const records = [rec('a', 'food'), rec('b', 'transport')];
  const snapshot = JSON.parse(JSON.stringify(records));

  const result = filterByCategory(records, 'food');

  assert.deepStrictEqual(records, snapshot, '入参数组与元素不能被修改');
  assert.notStrictEqual(result, records, '命中时必须返回新数组');
  assert.strictEqual(records.length, 2, '入参数组长度不变');
});

test('保持入参原有顺序', () => {
  const records = [rec('c', 'food'), rec('a', 'food'), rec('b', 'food')];
  assert.deepStrictEqual(
    filterByCategory(records, 'food').map((r) => r.id),
    ['c', 'a', 'b']
  );
});

test('跳过非法记录', () => {
  const records = [rec('ok', 'food'), null, undefined, 'not-a-record', { id: 'no-category' }];
  assert.deepStrictEqual(
    filterByCategory(records, 'food').map((r) => r.id),
    ['ok']
  );
});

test('非数组入参在非空条件下返回空数组', () => {
  for (const bad of [null, undefined, 'records', 42, {}]) {
    assert.deepStrictEqual(filterByCategory(bad, 'food'), []);
  }
});