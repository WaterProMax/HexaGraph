'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { filterByMonth } = require('../../src/list/filterMonth.js');

/** 构造一条最小记录 */
function rec(id, date, extra) {
  return Object.assign(
    { id, date, type: 'expense', amount_cents: 100, category_id: 'food', note: '' },
    extra
  );
}

/** 取出 id 序列，便于断言顺序 */
function ids(records) {
  return records.map((r) => r.id);
}

test('跨月数据：只返回目标月份记录', () => {
  const records = [
    rec('may-01', '2024-05-01'),
    rec('jun-01', '2024-06-01'),
    rec('may-31', '2024-05-31'),
    rec('apr-30', '2024-04-30'),
    rec('jun-15', '2024-06-15')
  ];

  assert.deepStrictEqual(ids(filterByMonth(records, '2024-05')), ['may-31', 'may-01']);
  assert.deepStrictEqual(ids(filterByMonth(records, '2024-06')), ['jun-15', 'jun-01']);
  assert.deepStrictEqual(ids(filterByMonth(records, '2024-04')), ['apr-30']);
});

test('结果严格按日期倒序（与入参顺序无关）', () => {
  const records = [
    rec('a', '2024-05-10'),
    rec('b', '2024-05-28'),
    rec('c', '2024-05-02'),
    rec('d', '2024-05-19')
  ];
  assert.deepStrictEqual(ids(filterByMonth(records, '2024-05')), ['b', 'd', 'a', 'c']);
});

test('同日期按记录编号倒序，保证稳定', () => {
  const records = [
    rec('id-1', '2024-05-10'),
    rec('id-3', '2024-05-10'),
    rec('id-2', '2024-05-10')
  ];
  assert.deepStrictEqual(ids(filterByMonth(records, '2024-05')), ['id-3', 'id-2', 'id-1']);
});

test('同日期倒序与入参顺序无关（打乱后结果一致）', () => {
  const base = [
    rec('x', '2024-05-10'),
    rec('y', '2024-05-10'),
    rec('z', '2024-05-10')
  ];
  const shuffled = [base[2], base[0], base[1]];
  assert.deepStrictEqual(ids(filterByMonth(base, '2024-05')), ['z', 'y', 'x']);
  assert.deepStrictEqual(ids(filterByMonth(shuffled, '2024-05')), ['z', 'y', 'x']);
});

test('month 为空时返回全部记录并保持倒序', () => {
  const records = [
    rec('may', '2024-05-15'),
    rec('jun', '2024-06-01'),
    rec('apr', '2024-04-30')
  ];
  const expected = ['jun', 'may', 'apr'];
  for (const month of [undefined, null, '']) {
    assert.deepStrictEqual(ids(filterByMonth(records, month)), expected);
  }
  // 省略第二个参数同样视为空
  assert.deepStrictEqual(ids(filterByMonth(records)), expected);
});

test('跨年边界：12 月与次年 1 月互不混入，且整体倒序正确', () => {
  const records = [
    rec('dec-01', '2024-12-01'),
    rec('jan-01', '2025-01-01'),
    rec('dec-31', '2024-12-31'),
    rec('jan-15', '2025-01-15')
  ];

  assert.deepStrictEqual(ids(filterByMonth(records, '2024-12')), ['dec-31', 'dec-01']);
  assert.deepStrictEqual(ids(filterByMonth(records, '2025-01')), ['jan-15', 'jan-01']);
  assert.deepStrictEqual(ids(filterByMonth(records, '')), [
    'jan-15',
    'jan-01',
    'dec-31',
    'dec-01'
  ]);
});

test('目标月份无记录时返回空数组', () => {
  const records = [rec('a', '2024-05-15'), rec('b', '2024-07-01')];
  const result = filterByMonth(records, '2024-06');
  assert.ok(Array.isArray(result));
  assert.strictEqual(result.length, 0);
});

test('空记录数组返回空数组', () => {
  assert.deepStrictEqual(filterByMonth([], '2024-05'), []);
  assert.deepStrictEqual(filterByMonth([], ''), []);
});

test('不修改入参数组与记录对象，且返回新数组', () => {
  const records = [rec('a', '2024-05-15'), rec('b', '2024-06-01')];
  const snapshot = JSON.parse(JSON.stringify(records));
  const result = filterByMonth(records, '2024-05');

  assert.deepStrictEqual(records, snapshot, '入参数组与元素不能被修改');
  assert.notStrictEqual(result, records, '必须返回新数组');
  assert.strictEqual(records.length, 2, '入参数组长度不变');
});

test('跳过非法记录与非法日期', () => {
  const records = [
    rec('ok', '2024-05-15'),
    null,
    undefined,
    'not-a-record',
    { id: 'no-date' },
    rec('bad-date', '2024-05-32'),
    rec('', '2024-05-16')
  ];
  assert.deepStrictEqual(ids(filterByMonth(records, '2024-05')), ['ok']);
});

test('非空但非法的 month 返回空数组，非数组入参返回空数组', () => {
  const records = [rec('a', '2024-05-15')];
  for (const month of ['2024-5', '2024-13', '2024-00', '202405', 202405, {}]) {
    assert.deepStrictEqual(filterByMonth(records, month), [], '非法月份应返回空数组');
  }
  for (const bad of [null, undefined, 'records', 42, {}]) {
    assert.deepStrictEqual(filterByMonth(bad, '2024-05'), [], '非数组入参应返回空数组');
  }
});

test('闰日记录可正常过滤与排序', () => {
  const records = [
    rec('feb-28', '2024-02-28'),
    rec('feb-29', '2024-02-29'),
    rec('mar-01', '2024-03-01')
  ];
  assert.deepStrictEqual(ids(filterByMonth(records, '2024-02')), ['feb-29', 'feb-28']);
  assert.deepStrictEqual(ids(filterByMonth(records, '')), ['mar-01', 'feb-29', 'feb-28']);
});