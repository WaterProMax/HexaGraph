'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { listMonths } = require('../../src/list/availableMonths.js');

/** 构造一条最小记录 */
function rec(id, date, extra) {
  return Object.assign(
    { id, date, type: 'expense', amount_cents: 100, category_id: 'food', note: '' },
    extra
  );
}

test('跨年数据：月份去重且严格倒序（最新在前）', () => {
  const records = [
    rec('a', '2024-12-01'),
    rec('b', '2025-01-15'),
    rec('c', '2024-11-30'),
    rec('d', '2025-02-01'),
    rec('e', '2023-12-31')
  ];
  assert.deepStrictEqual(listMonths(records), ['2025-02', '2025-01', '2024-12', '2024-11', '2023-12']);
});

test('重复月份只出现一次', () => {
  const records = [
    rec('a', '2024-05-01'),
    rec('b', '2024-05-02'),
    rec('c', '2024-05-31'),
    rec('d', '2024-06-01'),
    rec('e', '2024-06-30')
  ];
  assert.deepStrictEqual(listMonths(records), ['2024-06', '2024-05']);
});

test('结果与入参顺序无关', () => {
  const base = [rec('a', '2024-03-01'), rec('b', '2024-01-01'), rec('c', '2024-02-01')];
  const shuffled = [base[2], base[0], base[1]];
  assert.deepStrictEqual(listMonths(base), ['2024-03', '2024-02', '2024-01']);
  assert.deepStrictEqual(listMonths(shuffled), ['2024-03', '2024-02', '2024-01']);
});

test('空记录集返回空数组', () => {
  assert.deepStrictEqual(listMonths([]), []);
});

test('非数组入参返回空数组', () => {
  for (const bad of [null, undefined, 'records', 42, {}]) {
    assert.deepStrictEqual(listMonths(bad), []);
  }
});

test('跳过非法记录与非法日期', () => {
  const records = [
    rec('ok', '2024-05-15'),
    null,
    undefined,
    'not-a-record',
    { id: 'no-date' },
    rec('bad-date', '2024-05-32'),
    rec('bad-month', '2024-13-01'),
    rec('bad-format', '2024-5-1')
  ];
  assert.deepStrictEqual(listMonths(records), ['2024-05']);
});

test('闰日记录可正常提取月份', () => {
  const records = [rec('feb-29', '2024-02-29'), rec('mar-01', '2024-03-01')];
  assert.deepStrictEqual(listMonths(records), ['2024-03', '2024-02']);
});

test('不修改入参数组与记录对象，且返回新数组', () => {
  const records = [rec('a', '2024-05-15'), rec('b', '2024-06-01')];
  const snapshot = JSON.parse(JSON.stringify(records));
  const result = listMonths(records);

  assert.deepStrictEqual(records, snapshot, '入参数组与元素不能被修改');
  assert.notStrictEqual(result, records, '必须返回新数组');
  assert.strictEqual(records.length, 2, '入参数组长度不变');
});