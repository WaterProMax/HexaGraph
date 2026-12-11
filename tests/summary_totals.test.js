'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { totals } = require('../src/summary/totals.js');

/** 构造一条最小记录 */
function rec(id, type, amountCents, extra) {
  return Object.assign(
    {
      id,
      date: '2024-05-15',
      type,
      amount_cents: amountCents,
      category_id: type === 'income' ? 'salary' : 'food',
      note: ''
    },
    extra
  );
}

test('5 笔支出 + 1 笔收入：支出合计等于逐笔分位之和，收入合计等于该笔收入，结余为两者之差', () => {
  const expenses = [1234, 5678, 99, 20000, 3050];
  const income = 500000;

  const records = [
    rec('e1', 'expense', expenses[0]),
    rec('e2', 'expense', expenses[1]),
    rec('e3', 'expense', expenses[2]),
    rec('e4', 'expense', expenses[3]),
    rec('e5', 'expense', expenses[4]),
    rec('i1', 'income', income)
  ];

  // 手工逐笔分位相加
  let manualExpense = 0;
  for (const cents of expenses) manualExpense += cents;

  const result = totals(records);

  assert.strictEqual(result.expense_total_cents, manualExpense);
  assert.strictEqual(result.expense_total_cents, 30061);
  assert.strictEqual(result.income_total_cents, income);
  assert.strictEqual(result.balance_cents, income - manualExpense);
  assert.strictEqual(result.balance_cents, 469939);
  assert.ok(Number.isInteger(result.expense_total_cents));
  assert.ok(Number.isInteger(result.income_total_cents));
  assert.ok(Number.isInteger(result.balance_cents));
});

test('收入独立累加，不冲减支出合计', () => {
  const records = [
    rec('e1', 'expense', 1000),
    rec('i1', 'income', 1000),
    rec('i2', 'income', 250)
  ];
  const result = totals(records);
  assert.strictEqual(result.expense_total_cents, 1000, '收入不能冲减支出');
  assert.strictEqual(result.income_total_cents, 1250);
  assert.strictEqual(result.balance_cents, 250);
});

test('只有支出：收入合计为 0，结余为负的支出合计', () => {
  const records = [
    rec('e1', 'expense', 1999),
    rec('e2', 'expense', 1),
    rec('e3', 'expense', 50000)
  ];
  const result = totals(records);
  assert.strictEqual(result.expense_total_cents, 52000);
  assert.strictEqual(result.income_total_cents, 0);
  assert.strictEqual(result.balance_cents, -52000);
});

test('只有收入：支出合计为 0，结余等于收入合计', () => {
  const records = [rec('i1', 'income', 88888), rec('i2', 'income', 11112)];
  const result = totals(records);
  assert.strictEqual(result.expense_total_cents, 0);
  assert.strictEqual(result.income_total_cents, 100000);
  assert.strictEqual(result.balance_cents, 100000);
});

test('空数组：三项均为 0', () => {
  assert.deepStrictEqual(totals([]), {
    expense_total_cents: 0,
    income_total_cents: 0,
    balance_cents: 0
  });
});

test('非数组入参：三项均为 0', () => {
  for (const bad of [null, undefined, 'records', 42, {}]) {
    assert.deepStrictEqual(totals(bad), {
      expense_total_cents: 0,
      income_total_cents: 0,
      balance_cents: 0
    });
  }
});

test('跳过非法记录与非法金额，不产生 NaN', () => {
  const records = [
    rec('ok', 'expense', 100),
    null,
    undefined,
    'not-a-record',
    { id: 'no-type', amount_cents: 500 },
    { id: 'bad-type', type: 'transfer', amount_cents: 500 },
    { id: 'zero', type: 'expense', amount_cents: 0 },
    { id: 'negative', type: 'expense', amount_cents: -100 },
    { id: 'float', type: 'expense', amount_cents: 10.5 },
    { id: 'string', type: 'expense', amount_cents: '100' },
    { id: 'nan', type: 'income', amount_cents: NaN }
  ];
  const result = totals(records);
  assert.strictEqual(result.expense_total_cents, 100);
  assert.strictEqual(result.income_total_cents, 0);
  assert.strictEqual(result.balance_cents, -100);
});

test('不修改入参数组与记录对象', () => {
  const records = [rec('e1', 'expense', 100), rec('i1', 'income', 300)];
  const snapshot = JSON.parse(JSON.stringify(records));
  totals(records);
  assert.deepStrictEqual(records, snapshot);
});

test('合计与逐笔分位累加恒等（含 0.1+0.2 类分位场景）', () => {
  const amounts = [10, 20, 1, 999, 12345, 7];
  const records = amounts.map((cents, i) => rec('e' + i, 'expense', cents));
  const result = totals(records);
  let manual = 0;
  for (const cents of amounts) manual += cents;
  assert.strictEqual(result.expense_total_cents, manual);
  assert.strictEqual(result.expense_total_cents, 13382);
});