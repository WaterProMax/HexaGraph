'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { toMonthKey, filterByMonth } = require('../src/summary/month.js');

/** 构造一条最小记录 */
function rec(id, date, extra) {
  return Object.assign(
    { id, date, type: 'expense', amount_cents: 100, category_id: 'food', note: '' },
    extra
  );
}

test('toMonthKey 把 2024-05-15 推导为 2024-05', () => {
  assert.strictEqual(toMonthKey('2024-05-15'), '2024-05');
});

test('toMonthKey 对月初、月末、闰日都取前 7 位', () => {
  assert.strictEqual(toMonthKey('2024-01-01'), '2024-01');
  assert.strictEqual(toMonthKey('2024-01-31'), '2024-01');
  assert.strictEqual(toMonthKey('2024-02-29'), '2024-02');
  assert.strictEqual(toMonthKey('2023-12-31'), '2023-12');
});

test('toMonthKey 跨年边界：12 月与次年 1 月不相等', () => {
  const dec = toMonthKey('2024-12-31');
  const jan = toMonthKey('2025-01-01');
  assert.strictEqual(dec, '2024-12');
  assert.strictEqual(jan, '2025-01');
  assert.notStrictEqual(dec, jan);
});

test('toMonthKey 对非法输入返回 null', () => {
  const bad = [
    '',
    '2024-5-15',
    '2024/05/15',
    '20240515',
    '2024-13-01',
    '2024-00-10',
    '2023-02-29',
    '2024-04-31',
    '2024-05-15T00:00:00Z',
    20240515,
    null,
    undefined,
    {},
    []
  ];
  for (const value of bad) {
    assert.strictEqual(toMonthKey(value), null, '非法输入应返回 null：' + String(value));
  }
});

test('filterByMonth 只返回该月记录', () => {
  const records = [
    rec('a', '2024-05-01'),
    rec('b', '2024-05-31'),
    rec('c', '2024-06-01'),
    rec('d', '2024-04-30')
  ];
  const may = filterByMonth(records, '2024-05');
  assert.deepStrictEqual(may.map((r) => r.id), ['a', 'b']);
});

test('补记到上月 15 日的记录只出现在上月过滤结果中', () => {
  // 当前月为 2024-06，补记一笔日期为上月 15 日的记录
  const records = [
    rec('current-1', '2024-06-02'),
    rec('backfill', '2024-05-15', { note: '补记上月' }),
    rec('current-2', '2024-06-20')
  ];

  const june = filterByMonth(records, '2024-06');
  const may = filterByMonth(records, '2024-05');

  assert.deepStrictEqual(june.map((r) => r.id), ['current-1', 'current-2']);
  assert.deepStrictEqual(may.map((r) => r.id), ['backfill']);
  assert.ok(
    june.every((r) => r.id !== 'backfill'),
    '补记到上月的记录不能出现在本月结果中'
  );
});

test('跨年边界：12 月记录不出现在次年 1 月结果中', () => {
  const records = [
    rec('dec-31', '2024-12-31'),
    rec('dec-01', '2024-12-01'),
    rec('jan-01', '2025-01-01'),
    rec('jan-15', '2025-01-15')
  ];

  assert.deepStrictEqual(
    filterByMonth(records, '2024-12').map((r) => r.id),
    ['dec-31', 'dec-01']
  );
  assert.deepStrictEqual(
    filterByMonth(records, '2025-01').map((r) => r.id),
    ['jan-01', 'jan-15']
  );
});

test('当月为空时返回空数组', () => {
  const records = [rec('a', '2024-05-15'), rec('b', '2024-07-01')];
  const result = filterByMonth(records, '2024-06');
  assert.ok(Array.isArray(result));
  assert.strictEqual(result.length, 0);
});

test('空记录数组返回空数组', () => {
  assert.deepStrictEqual(filterByMonth([], '2024-05'), []);
});

test('filterByMonth 不修改入参数组与记录对象', () => {
  const records = [rec('a', '2024-05-15'), rec('b', '2024-06-01')];
  const snapshot = JSON.parse(JSON.stringify(records));
  const result = filterByMonth(records, '2024-05');

  assert.deepStrictEqual(records, snapshot, '入参数组与元素不能被修改');
  assert.notStrictEqual(result, records, '必须返回新数组');
  assert.strictEqual(records.length, 2, '入参数组长度不变');
});

test('filterByMonth 保持入参原有顺序', () => {
  const records = [
    rec('c', '2024-05-20'),
    rec('a', '2024-05-01'),
    rec('b', '2024-05-10')
  ];
  assert.deepStrictEqual(
    filterByMonth(records, '2024-05').map((r) => r.id),
    ['c', 'a', 'b']
  );
});

test('filterByMonth 跳过非法记录与非法日期', () => {
  const records = [
    rec('ok', '2024-05-15'),
    null,
    undefined,
    'not-a-record',
    { id: 'no-date' },
    rec('bad-date', '2024-05-32')
  ];
  assert.deepStrictEqual(
    filterByMonth(records, '2024-05').map((r) => r.id),
    ['ok']
  );
});

test('filterByMonth 对非法 month 或非数组入参返回空数组', () => {
  const records = [rec('a', '2024-05-15')];
  for (const month of ['', '2024-5', '2024-13', '2024-00', '202405', null, undefined, 202405]) {
    assert.deepStrictEqual(filterByMonth(records, month), [], '非法月份应返回空数组');
  }
  for (const bad of [null, undefined, 'records', 42, {}]) {
    assert.deepStrictEqual(filterByMonth(bad, '2024-05'), [], '非数组入参应返回空数组');
  }
});

test('按月过滤结果与逐条推导的月份键一致', () => {
  const records = [
    rec('a', '2024-01-31'),
    rec('b', '2024-02-29'),
    rec('c', '2024-12-31'),
    rec('d', '2025-01-01')
  ];
  for (const month of ['2024-01', '2024-02', '2024-12', '2025-01']) {
    const expected = records.filter((r) => toMonthKey(r.date) === month).map((r) => r.id);
    assert.deepStrictEqual(filterByMonth(records, month).map((r) => r.id), expected);
  }
});