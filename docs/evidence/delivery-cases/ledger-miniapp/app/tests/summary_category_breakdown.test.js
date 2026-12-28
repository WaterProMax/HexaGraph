'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { breakdownByCategory } = require('../src/summary/category_breakdown.js');
const { totals } = require('../src/summary/totals.js');

/** 构造一条最小记录 */
function rec(id, type, amountCents, categoryId) {
  return {
    id,
    date: '2024-05-15',
    type,
    amount_cents: amountCents,
    category_id: categoryId,
    note: ''
  };
}

/** 把结果转成 { category_id: amount_cents } 便于断言 */
function toMap(list) {
  const map = {};
  for (const item of list) map[item.category_id] = item.amount_cents;
  return map;
}

/** 分类金额之和 */
function sumOf(list) {
  let total = 0;
  for (const item of list) total += item.amount_cents;
  return total;
}

test('3 个分类混合：按分类正确聚合，各分类金额之和在分位等于支出合计', () => {
  const records = [
    rec('e1', 'expense', 1234, 'food'),
    rec('e2', 'expense', 5678, 'transport'),
    rec('e3', 'expense', 99, 'food'),
    rec('e4', 'expense', 20000, 'shopping'),
    rec('e5', 'expense', 3050, 'transport'),
    rec('i1', 'income', 500000, 'salary')
  ];

  const result = breakdownByCategory(records);
  assert.strictEqual(result.length, 3, '应只有 3 个支出分类');
  assert.deepStrictEqual(toMap(result), {
    food: 1333,
    transport: 8728,
    shopping: 20000
  });

  // 完成定义：各分类金额之和在分位等于支出合计
  assert.strictEqual(sumOf(result), totals(records).expense_total_cents);
  assert.strictEqual(sumOf(result), 30061);
  for (const item of result) {
    assert.ok(Number.isInteger(item.amount_cents), '金额必须是整数分');
    assert.ok(item.amount_cents > 0, '不含金额为 0 的分类');
    assert.strictEqual(typeof item.category_id, 'string');
  }
});

test('同分类多笔合并：同一 category_id 的多笔支出累加为一笔', () => {
  const records = [
    rec('e1', 'expense', 10, 'food'),
    rec('e2', 'expense', 20, 'food'),
    rec('e3', 'expense', 1, 'food'),
    rec('e4', 'expense', 999, 'food')
  ];

  const result = breakdownByCategory(records);
  assert.strictEqual(result.length, 1);
  assert.deepStrictEqual(result[0], { category_id: 'food', amount_cents: 1030 });
  assert.strictEqual(sumOf(result), totals(records).expense_total_cents);
});

test('只含收入记录时返回空数组', () => {
  const records = [
    rec('i1', 'income', 88888, 'salary'),
    rec('i2', 'income', 11112, 'bonus')
  ];
  assert.deepStrictEqual(breakdownByCategory(records), []);
});

test('空数组与非数组入参返回空数组', () => {
  assert.deepStrictEqual(breakdownByCategory([]), []);
  for (const bad of [null, undefined, 'records', 42, {}]) {
    assert.deepStrictEqual(breakdownByCategory(bad), []);
  }
});

test('跳过非法记录与非法金额，不产生 NaN 或 0 金额分类', () => {
  const records = [
    rec('ok', 'expense', 100, 'food'),
    null,
    undefined,
    'not-a-record',
    { id: 'no-type', amount_cents: 500, category_id: 'food' },
    { id: 'bad-type', type: 'transfer', amount_cents: 500, category_id: 'food' },
    { id: 'zero', type: 'expense', amount_cents: 0, category_id: 'food' },
    { id: 'negative', type: 'expense', amount_cents: -100, category_id: 'food' },
    { id: 'float', type: 'expense', amount_cents: 10.5, category_id: 'food' },
    { id: 'string', type: 'expense', amount_cents: '100', category_id: 'food' },
    { id: 'nan', type: 'expense', amount_cents: NaN, category_id: 'food' },
    { id: 'no-cat', type: 'expense', amount_cents: 700 },
    { id: 'blank-cat', type: 'expense', amount_cents: 700, category_id: '   ' }
  ];

  const result = breakdownByCategory(records);
  assert.deepStrictEqual(result, [{ category_id: 'food', amount_cents: 100 }]);

  // 与“仅含合法支出记录”的支出合计一致（缺分类的记录无法归类，不计入分类汇总）
  const validExpenses = records.filter(
    (r) => r && typeof r === 'object' && r.type === 'expense' && r.category_id === 'food'
  );
  assert.strictEqual(sumOf(result), totals(validExpenses).expense_total_cents);
});

test('不修改入参数组与记录对象', () => {
  const records = [
    rec('e1', 'expense', 100, 'food'),
    rec('e2', 'expense', 200, 'transport'),
    rec('i1', 'income', 300, 'salary')
  ];
  const snapshot = JSON.parse(JSON.stringify(records));
  breakdownByCategory(records);
  assert.deepStrictEqual(records, snapshot);
});

test('随机多笔支出：分类求和与逐笔分位累加恒等，且等于支出合计', () => {
  const categories = ['food', 'transport', 'shopping', 'fun'];
  const records = [];
  const expected = {};
  let seed = 12345;
  for (let i = 0; i < 200; i += 1) {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    const cents = (seed % 99999) + 1;
    const categoryId = categories[seed % categories.length];
    records.push(rec('e' + i, 'expense', cents, categoryId));
    expected[categoryId] = (expected[categoryId] || 0) + cents;
  }
  // 混入收入，必须被忽略
  records.push(rec('i1', 'income', 777777, 'salary'));

  const result = breakdownByCategory(records);
  assert.deepStrictEqual(toMap(result), expected);
  assert.strictEqual(sumOf(result), totals(records).expense_total_cents);
});