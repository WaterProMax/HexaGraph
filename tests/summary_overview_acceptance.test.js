'use strict';

/**
 * W4-08 验收测试：支出 / 收入 / 结余（F-04 / F-05 / N-03 / C5）。
 *
 * 直接对 monthlyOverview 断言验收标准：
 *   1. 本月 5 笔支出 + 1 笔收入时，支出合计等于 5 笔之和、收入合计等于该笔收入、
 *      结余等于两者之差；
 *   2. 跨月记录不计入本月合计；
 *   3. 空月份三项为 0；
 *   4. 金额为分整数，显示两位小数。
 *
 * 只写测试，不改实现。
 */

const test = require('node:test');
const assert = require('node:assert');

const { monthlyOverview } = require('../src/summary/index.js');
const { formatCents } = require('../src/summary/money.js');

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

/** 逐笔分位手工累加（不使用被测实现） */
function manualSum(list) {
  let total = 0;
  for (const cents of list) total += cents;
  return total;
}

/** 断言三项合计均为整数分 */
function assertIntegerCents(result) {
  for (const key of ['expense_total_cents', 'income_total_cents', 'balance_cents']) {
    assert.strictEqual(
      Number.isInteger(result[key]),
      true,
      `${key} 必须是整数分，实际 ${String(result[key])}`
    );
    assert.strictEqual(Number.isNaN(result[key]), false, `${key} 不能是 NaN`);
  }
}

test('验收 1：本月 5 笔支出 + 1 笔收入，支出合计 / 收入合计 / 结余均正确', () => {
  const expenseCents = [1234, 5678, 99, 20000, 3050];
  const incomeCents = 500000;

  const records = [
    rec('e1', '2024-05-01', 'expense', expenseCents[0], 'food'),
    rec('e2', '2024-05-05', 'expense', expenseCents[1], 'transport'),
    rec('e3', '2024-05-12', 'expense', expenseCents[2], 'food'),
    rec('e4', '2024-05-20', 'expense', expenseCents[3], 'shopping'),
    rec('e5', '2024-05-31', 'expense', expenseCents[4], 'transport'),
    rec('i1', '2024-05-15', 'income', incomeCents, 'salary')
  ];

  const expectedExpense = manualSum(expenseCents);
  const result = monthlyOverview('2024-05', records);

  assert.strictEqual(result.month, '2024-05');
  assertIntegerCents(result);

  // 支出合计等于 5 笔之和
  assert.strictEqual(result.expense_total_cents, expectedExpense);
  assert.strictEqual(result.expense_total_cents, 30061);

  // 收入合计等于该笔收入
  assert.strictEqual(result.income_total_cents, incomeCents);

  // 结余等于两者之差
  assert.strictEqual(result.balance_cents, incomeCents - expectedExpense);
  assert.strictEqual(result.balance_cents, 469939);
  assert.strictEqual(
    result.balance_cents,
    result.income_total_cents - result.expense_total_cents,
    '结余必须恒等于收入合计减支出合计'
  );

  // 分类金额之和等于支出合计（C5 恒等式）
  let breakdownSum = 0;
  for (const item of result.category_breakdown) breakdownSum += item.amount_cents;
  assert.strictEqual(breakdownSum, result.expense_total_cents);
});

test('验收 1b：支出大于收入时结余为负，且仍等于两者之差', () => {
  const expenseCents = [10000, 20000, 30000, 40000, 50000];
  const incomeCents = 5000;

  const records = [
    rec('e1', '2024-05-02', 'expense', expenseCents[0], 'food'),
    rec('e2', '2024-05-03', 'expense', expenseCents[1], 'food'),
    rec('e3', '2024-05-04', 'expense', expenseCents[2], 'transport'),
    rec('e4', '2024-05-05', 'expense', expenseCents[3], 'transport'),
    rec('e5', '2024-05-06', 'expense', expenseCents[4], 'shopping'),
    rec('i1', '2024-05-07', 'income', incomeCents, 'salary')
  ];

  const expectedExpense = manualSum(expenseCents);
  const result = monthlyOverview('2024-05', records);

  assertIntegerCents(result);
  assert.strictEqual(result.expense_total_cents, expectedExpense);
  assert.strictEqual(result.expense_total_cents, 150000);
  assert.strictEqual(result.income_total_cents, incomeCents);
  assert.strictEqual(result.balance_cents, incomeCents - expectedExpense);
  assert.strictEqual(result.balance_cents, -145000);
  assert.ok(result.balance_cents < 0, '支出大于收入时结余应为负');
});

test('验收 2：跨月记录不计入本月合计', () => {
  const mayExpenses = [1234, 5678, 99, 20000, 3050];
  const mayIncome = 500000;

  const records = [
    // 本月：5 笔支出 + 1 笔收入
    rec('e1', '2024-05-01', 'expense', mayExpenses[0], 'food'),
    rec('e2', '2024-05-05', 'expense', mayExpenses[1], 'transport'),
    rec('e3', '2024-05-12', 'expense', mayExpenses[2], 'food'),
    rec('e4', '2024-05-20', 'expense', mayExpenses[3], 'shopping'),
    rec('e5', '2024-05-31', 'expense', mayExpenses[4], 'transport'),
    rec('i1', '2024-05-15', 'income', mayIncome, 'salary'),
    // 上月
    rec('x1', '2024-04-30', 'expense', 777777, 'food'),
    rec('x2', '2024-04-01', 'income', 888888, 'salary'),
    // 下月
    rec('y1', '2024-06-01', 'expense', 999999, 'food'),
    rec('y2', '2024-06-30', 'income', 111111, 'salary'),
    // 跨年
    rec('z1', '2023-05-15', 'expense', 555555, 'food'),
    rec('z2', '2025-05-15', 'income', 222222, 'salary')
  ];

  const expectedExpense = manualSum(mayExpenses);
  const result = monthlyOverview('2024-05', records);

  assertIntegerCents(result);
  assert.strictEqual(result.expense_total_cents, expectedExpense, '跨月支出不得计入本月');
  assert.strictEqual(result.expense_total_cents, 30061);
  assert.strictEqual(result.income_total_cents, mayIncome, '跨月收入不得计入本月');
  assert.strictEqual(result.balance_cents, mayIncome - expectedExpense);

  // 跨月记录确实被计入它们各自的月份，说明不是被整体丢弃
  const april = monthlyOverview('2024-04', records);
  assert.strictEqual(april.expense_total_cents, 777777);
  assert.strictEqual(april.income_total_cents, 888888);

  const june = monthlyOverview('2024-06', records);
  assert.strictEqual(june.expense_total_cents, 999999);
  assert.strictEqual(june.income_total_cents, 111111);
});

test('验收 3：空月份三项为 0', () => {
  const records = [
    rec('e1', '2024-05-01', 'expense', 1234, 'food'),
    rec('i1', '2024-05-15', 'income', 500000, 'salary')
  ];

  const result = monthlyOverview('2024-07', records);

  assert.strictEqual(result.month, '2024-07');
  assertIntegerCents(result);
  assert.strictEqual(result.expense_total_cents, 0);
  assert.strictEqual(result.income_total_cents, 0);
  assert.strictEqual(result.balance_cents, 0);
  assert.deepStrictEqual(result.category_breakdown, []);

  // 完全没有记录时同样为 0
  const empty = monthlyOverview('2024-07', []);
  assertIntegerCents(empty);
  assert.strictEqual(empty.expense_total_cents, 0);
  assert.strictEqual(empty.income_total_cents, 0);
  assert.strictEqual(empty.balance_cents, 0);
});

test('验收 4：金额为分整数，显示两位小数', () => {
  const expenseCents = [1234, 5678, 99, 20000, 3050];
  const incomeCents = 500000;

  const records = [
    rec('e1', '2024-05-01', 'expense', expenseCents[0], 'food'),
    rec('e2', '2024-05-05', 'expense', expenseCents[1], 'transport'),
    rec('e3', '2024-05-12', 'expense', expenseCents[2], 'food'),
    rec('e4', '2024-05-20', 'expense', expenseCents[3], 'shopping'),
    rec('e5', '2024-05-31', 'expense', expenseCents[4], 'transport'),
    rec('i1', '2024-05-15', 'income', incomeCents, 'salary')
  ];

  const result = monthlyOverview('2024-05', records);
  assertIntegerCents(result);

  // 分整数 -> 两位小数显示
  assert.strictEqual(formatCents(result.expense_total_cents), '300.61');
  assert.strictEqual(formatCents(result.income_total_cents), '5000.00');
  assert.strictEqual(formatCents(result.balance_cents), '4699.39');

  // 显示字符串恒为两位小数
  for (const key of ['expense_total_cents', 'income_total_cents', 'balance_cents']) {
    const text = formatCents(result[key]);
    assert.match(text, /^-?\d+\.\d{2}$/, `${key} 显示必须为两位小数，实际 ${text}`);
  }

  // 空月份同样显示两位小数
  const empty = monthlyOverview('2024-07', records);
  assert.strictEqual(formatCents(empty.expense_total_cents), '0.00');
  assert.strictEqual(formatCents(empty.income_total_cents), '0.00');
  assert.strictEqual(formatCents(empty.balance_cents), '0.00');

  // 分位精度：0.1 元 + 0.2 元 = 0.30 元，不出现浮点误差
  const tiny = monthlyOverview('2024-05', [
    rec('t1', '2024-05-01', 'expense', 10, 'food'),
    rec('t2', '2024-05-02', 'expense', 20, 'food')
  ]);
  assert.strictEqual(tiny.expense_total_cents, 30);
  assert.strictEqual(formatCents(tiny.expense_total_cents), '0.30');
});