'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { monthlyOverview } = require('../src/summary/index.js');

/** 构造一条最小记录 */
function rec(id, date, type, amountCents, categoryId) {
  return {
    id,
    date,
    type,
    amount_cents: amountCents,
    category_id: categoryId,
    note: ''
  };
}

/** 分类金额之和 */
function sumAmounts(list) {
  let total = 0;
  for (const item of list) total += item.amount_cents;
  return total;
}

/** 分类百分比之和 */
function sumPercents(list) {
  let total = 0;
  for (const item of list) total += item.percent;
  return total;
}

/** 断言返回结构符合 C5 契约 */
function assertC5Shape(result, expectedMonth) {
  assert.ok(result && typeof result === 'object', '返回值必须是对象');
  assert.deepStrictEqual(
    Object.keys(result).sort(),
    [
      'balance_cents',
      'category_breakdown',
      'expense_total_cents',
      'income_total_cents',
      'month'
    ],
    'C5 字段必须齐全且无多余字段'
  );

  assert.strictEqual(typeof result.month, 'string');
  assert.strictEqual(result.month, expectedMonth);

  for (const key of ['expense_total_cents', 'income_total_cents', 'balance_cents']) {
    assert.ok(Number.isInteger(result[key]), `${key} 必须是整数分`);
    assert.ok(!Number.isNaN(result[key]), `${key} 不能是 NaN`);
  }

  assert.ok(Array.isArray(result.category_breakdown), 'category_breakdown 必须是数组');
  for (const item of result.category_breakdown) {
    assert.ok(item && typeof item === 'object');
    assert.deepStrictEqual(
      Object.keys(item).sort(),
      ['amount_cents', 'category_id', 'percent'],
      '分类项字段必须齐全'
    );
    assert.strictEqual(typeof item.category_id, 'string');
    assert.ok(item.category_id.trim() !== '', 'category_id 不能为空');
    assert.ok(Number.isInteger(item.amount_cents), 'amount_cents 必须是整数分');
    assert.ok(item.amount_cents > 0, 'amount_cents 必须为正');
    assert.ok(Number.isInteger(item.percent), 'percent 必须是整数');
    assert.ok(item.percent >= 0 && item.percent <= 100, 'percent 必须在 0–100');
  }

  assert.strictEqual(
    sumAmounts(result.category_breakdown),
    result.expense_total_cents,
    '分类金额之和必须等于支出合计'
  );
}

test('单次调用产出完整 C5 结构：字段齐全、类型正确', () => {
  const records = [
    rec('e1', '2024-05-01', 'expense', 1234, 'food'),
    rec('e2', '2024-05-15', 'expense', 5678, 'transport'),
    rec('e3', '2024-05-31', 'expense', 99, 'food'),
    rec('i1', '2024-05-10', 'income', 500000, 'salary')
  ];

  const result = monthlyOverview('2024-05', records);
  assertC5Shape(result, '2024-05');

  assert.strictEqual(result.expense_total_cents, 1234 + 5678 + 99);
  assert.strictEqual(result.income_total_cents, 500000);
  assert.strictEqual(result.balance_cents, 500000 - (1234 + 5678 + 99));
  assert.strictEqual(result.category_breakdown.length, 2);
});

test('只统计所选月份：其他月份记录被排除', () => {
  const records = [
    rec('e1', '2024-05-15', 'expense', 1000, 'food'),
    rec('e2', '2024-04-15', 'expense', 2000, 'food'),
    rec('e3', '2024-06-01', 'expense', 3000, 'food'),
    rec('i1', '2024-04-20', 'income', 9000, 'salary')
  ];

  const may = monthlyOverview('2024-05', records);
  assertC5Shape(may, '2024-05');
  assert.strictEqual(may.expense_total_cents, 1000);
  assert.strictEqual(may.income_total_cents, 0);
  assert.strictEqual(may.balance_cents, -1000);
  assert.deepStrictEqual(may.category_breakdown, [
    { category_id: 'food', amount_cents: 1000, percent: 100 }
  ]);

  const april = monthlyOverview('2024-04', records);
  assertC5Shape(april, '2024-04');
  assert.strictEqual(april.expense_total_cents, 2000);
  assert.strictEqual(april.income_total_cents, 9000);
  assert.strictEqual(april.balance_cents, 7000);
});

test('补记到往月的记录只计入往月概览', () => {
  const records = [
    rec('e1', '2024-05-20', 'expense', 500, 'food'),
    rec('e2', '2024-04-15', 'expense', 800, 'transport')
  ];

  const may = monthlyOverview('2024-05', records);
  assert.strictEqual(may.expense_total_cents, 500);
  assert.deepStrictEqual(may.category_breakdown, [
    { category_id: 'food', amount_cents: 500, percent: 100 }
  ]);

  const april = monthlyOverview('2024-04', records);
  assert.strictEqual(april.expense_total_cents, 800);
  assert.deepStrictEqual(april.category_breakdown, [
    { category_id: 'transport', amount_cents: 800, percent: 100 }
  ]);
});

test('跨年边界：12 月与次年 1 月互不混淆', () => {
  const records = [
    rec('e1', '2024-12-31', 'expense', 1200, 'food'),
    rec('e2', '2025-01-01', 'expense', 3400, 'food')
  ];

  const dec = monthlyOverview('2024-12', records);
  assertC5Shape(dec, '2024-12');
  assert.strictEqual(dec.expense_total_cents, 1200);

  const jan = monthlyOverview('2025-01', records);
  assertC5Shape(jan, '2025-01');
  assert.strictEqual(jan.expense_total_cents, 3400);
});

test('空月份：合计为 0，分类为空数组', () => {
  const records = [rec('e1', '2024-05-15', 'expense', 1000, 'food')];

  const result = monthlyOverview('2024-07', records);
  assertC5Shape(result, '2024-07');
  assert.strictEqual(result.expense_total_cents, 0);
  assert.strictEqual(result.income_total_cents, 0);
  assert.strictEqual(result.balance_cents, 0);
  assert.deepStrictEqual(result.category_breakdown, []);
});

test('空记录数组与非数组入参：返回零值结构', () => {
  for (const records of [[], null, undefined, 'records', 42]) {
    const result = monthlyOverview('2024-05', records);
    assertC5Shape(result, '2024-05');
    assert.strictEqual(result.expense_total_cents, 0);
    assert.strictEqual(result.income_total_cents, 0);
    assert.strictEqual(result.balance_cents, 0);
    assert.deepStrictEqual(result.category_breakdown, []);
  }
});

test('非法 month 入参：不抛错，返回零值结构', () => {
  const records = [rec('e1', '2024-05-15', 'expense', 1000, 'food')];
  for (const month of [null, undefined, '', '2024-13', '2024-5', 'abc', 202405]) {
    const result = monthlyOverview(month, records);
    assert.ok(result && typeof result === 'object');
    assert.strictEqual(result.expense_total_cents, 0);
    assert.strictEqual(result.income_total_cents, 0);
    assert.strictEqual(result.balance_cents, 0);
    assert.deepStrictEqual(result.category_breakdown, []);
  }
});

test('只有收入：支出合计为 0，分类为空，结余等于收入', () => {
  const records = [
    rec('i1', '2024-05-10', 'income', 123456, 'salary'),
    rec('i2', '2024-05-11', 'income', 6544, 'bonus')
  ];

  const result = monthlyOverview('2024-05', records);
  assertC5Shape(result, '2024-05');
  assert.strictEqual(result.expense_total_cents, 0);
  assert.strictEqual(result.income_total_cents, 130000);
  assert.strictEqual(result.balance_cents, 130000);
  assert.deepStrictEqual(result.category_breakdown, []);
});

test('多分类：分类金额之和等于支出合计，百分比为整数且合计落在 99%–101%', () => {
  const records = [
    rec('e1', '2024-05-02', 'expense', 1234, 'food'),
    rec('e2', '2024-05-03', 'expense', 5678, 'transport'),
    rec('e3', '2024-05-04', 'expense', 99, 'food'),
    rec('e4', '2024-05-05', 'expense', 20000, 'shopping'),
    rec('e5', '2024-05-06', 'expense', 3050, 'transport'),
    rec('i1', '2024-05-07', 'income', 500000, 'salary')
  ];

  const result = monthlyOverview('2024-05', records);
  assertC5Shape(result, '2024-05');

  assert.strictEqual(result.expense_total_cents, 30061);
  assert.strictEqual(result.income_total_cents, 500000);
  assert.strictEqual(result.balance_cents, 500000 - 30061);
  assert.strictEqual(result.category_breakdown.length, 3);

  const percentSum = sumPercents(result.category_breakdown);
  assert.ok(percentSum >= 99 && percentSum <= 101, `百分比之和应在 99–101，实际 ${percentSum}`);

  const byCategory = new Map(
    result.category_breakdown.map((item) => [item.category_id, item.amount_cents])
  );
  assert.strictEqual(byCategory.get('food'), 1234 + 99);
  assert.strictEqual(byCategory.get('transport'), 5678 + 3050);
  assert.strictEqual(byCategory.get('shopping'), 20000);
});

test('跳过非法记录与非法金额，不产生 NaN', () => {
  const records = [
    rec('e1', '2024-05-01', 'expense', 1000, 'food'),
    null,
    'bad',
    { id: 'e2', date: '2024-05-02', type: 'expense', amount_cents: NaN, category_id: 'food' },
    { id: 'e3', date: '2024-05-03', type: 'expense', amount_cents: 500, category_id: '' },
    { id: 'e4', date: 'not-a-date', type: 'expense', amount_cents: 700, category_id: 'food' },
    { id: 'e5', date: '2024-05-04', type: 'unknown', amount_cents: 900, category_id: 'food' }
  ];

  const result = monthlyOverview('2024-05', records);
  assertC5Shape(result, '2024-05');
  assert.strictEqual(result.expense_total_cents, 1000);
  assert.strictEqual(result.income_total_cents, 0);
  assert.strictEqual(result.balance_cents, -1000);
  assert.deepStrictEqual(result.category_breakdown, [
    { category_id: 'food', amount_cents: 1000, percent: 100 }
  ]);
});

test('不修改入参数组与记录对象', () => {
  const records = [
    rec('e1', '2024-05-01', 'expense', 1333, 'food'),
    rec('e2', '2024-05-02', 'expense', 8728, 'transport'),
    rec('i1', '2024-05-03', 'income', 100000, 'salary')
  ];
  const snapshot = JSON.parse(JSON.stringify(records));

  const result = monthlyOverview('2024-05', records);
  assert.deepStrictEqual(records, snapshot, '入参不得被修改');
  assert.notStrictEqual(result.category_breakdown[0], records[0]);
});

test('随机多分类：分类金额之和恒等于支出合计，百分比为整数', () => {
  let seed = 20240515;
  for (let round = 0; round < 40; round += 1) {
    const count = 1 + (round % 5);
    const records = [];
    let expectedExpense = 0;
    let expectedIncome = 0;

    for (let i = 0; i < count; i += 1) {
      seed = (seed * 1103515245 + 12345) % 2147483648;
      const cents = (seed % 100000) + 1;
      records.push(rec('e' + i, '2024-05-1' + (i % 10), 'expense', cents, 'c' + i));
      expectedExpense += cents;
    }
    seed = (seed * 1103515245 + 12345) % 2147483648;
    const incomeCents = (seed % 500000) + 1;
    records.push(rec('i0', '2024-05-20', 'income', incomeCents, 'salary'));
    expectedIncome += incomeCents;

    // 混入其他月份记录，确保被排除
    records.push(rec('x0', '2024-06-01', 'expense', 999999, 'c0'));

    const result = monthlyOverview('2024-05', records);
    assertC5Shape(result, '2024-05');
    assert.strictEqual(result.expense_total_cents, expectedExpense);
    assert.strictEqual(result.income_total_cents, expectedIncome);
    assert.strictEqual(result.balance_cents, expectedIncome - expectedExpense);
    assert.strictEqual(result.category_breakdown.length, count);
  }
});