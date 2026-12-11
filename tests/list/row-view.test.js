'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { toRowView, EXPENSE_SIGN, INCOME_SIGN } = require('../../src/list/rowView.js');

/** 构造一条最小记录 */
function rec(extra) {
  return Object.assign(
    {
      id: 'r1',
      date: '2024-05-20',
      type: 'expense',
      amount_cents: 3500,
      category_id: 'food',
      note: ''
    },
    extra
  );
}

test('导出 toRowView 函数', () => {
  assert.strictEqual(typeof toRowView, 'function');
});

test('金额：3500 分 → "35.00"', () => {
  const row = toRowView(rec({ amount_cents: 3500 }), '餐饮');
  assert.strictEqual(row.amount, '35.00');
});

test('金额：0 分 → "0.00"', () => {
  const row = toRowView(rec({ amount_cents: 0 }), '餐饮');
  assert.strictEqual(row.amount, '0.00');
});

test('金额：分位补零（5 分 → "0.05"，100 分 → "1.00"，123456 分 → "1234.56"）', () => {
  assert.strictEqual(toRowView(rec({ amount_cents: 5 }), '餐饮').amount, '0.05');
  assert.strictEqual(toRowView(rec({ amount_cents: 100 }), '餐饮').amount, '1.00');
  assert.strictEqual(toRowView(rec({ amount_cents: 123456 }), '餐饮').amount, '1234.56');
});

test('分类名称与日期原样透出', () => {
  const row = toRowView(rec({ date: '2024-02-29' }), '交通出行');
  assert.strictEqual(row.categoryName, '交通出行');
  assert.strictEqual(row.date, '2024-02-29');
});

test('空备注展示为空串', () => {
  assert.strictEqual(toRowView(rec({ note: '' }), '餐饮').note, '');
  assert.strictEqual(toRowView(rec({ note: undefined }), '餐饮').note, '');
  assert.strictEqual(toRowView(rec({ note: null }), '餐饮').note, '');
  assert.strictEqual(toRowView(rec({ note: '   ' }), '餐饮').note, '');
});

test('非空备注原样透出', () => {
  assert.strictEqual(toRowView(rec({ note: '午餐 咖啡' }), '餐饮').note, '午餐 咖啡');
});

test('支出带 "−" 符号（U+2212），金额文本为 "−35.00"', () => {
  const row = toRowView(rec({ type: 'expense', amount_cents: 3500 }), '餐饮');
  assert.strictEqual(row.sign, EXPENSE_SIGN);
  assert.strictEqual(row.sign, '\u2212');
  assert.strictEqual(row.amountText, '\u221235.00');
  assert.strictEqual(row.type, 'expense');
});

test('收入带 "+" 符号，金额文本为 "+35.00"', () => {
  const row = toRowView(rec({ type: 'income', amount_cents: 3500 }), '工资');
  assert.strictEqual(row.sign, INCOME_SIGN);
  assert.strictEqual(row.sign, '+');
  assert.strictEqual(row.amountText, '+35.00');
  assert.strictEqual(row.type, 'income');
});

test('收入 0 分同样带 "+" 符号', () => {
  const row = toRowView(rec({ type: 'income', amount_cents: 0 }), '工资');
  assert.strictEqual(row.amountText, '+0.00');
});

test('收支符号可区分：支出与收入金额文本不同', () => {
  const expense = toRowView(rec({ type: 'expense', amount_cents: 3500 }), '餐饮');
  const income = toRowView(rec({ type: 'income', amount_cents: 3500 }), '工资');
  assert.notStrictEqual(expense.amountText, income.amountText);
  assert.strictEqual(expense.amount, income.amount);
});

test('记录 id 原样透出', () => {
  assert.strictEqual(toRowView(rec({ id: 'abc-123' }), '餐饮').id, 'abc-123');
});

test('不修改入参记录对象，且返回新对象', () => {
  const record = rec({ note: '午餐' });
  const snapshot = JSON.parse(JSON.stringify(record));
  const row = toRowView(record, '餐饮');
  assert.deepStrictEqual(record, snapshot);
  assert.notStrictEqual(row, record);
});

test('非法记录入参抛 TypeError', () => {
  for (const bad of [null, undefined, 'record', 42, []]) {
    assert.throws(() => toRowView(bad, '餐饮'), TypeError);
  }
});

test('金额非整数分时抛 TypeError', () => {
  for (const bad of [35.5, '3500', NaN, Infinity, null, undefined]) {
    assert.throws(() => toRowView(rec({ amount_cents: bad }), '餐饮'), TypeError);
  }
});