'use strict';

/**
 * W4-07 测试：存储层 → 月度概览对接（F-05 / C1 / C5）。
 *
 * 用内存 fake storage 验证：
 *   1. 注入 fake 存储后，概览数值与手工计算一致；
 *   2. 只统计所选月份，其他月份记录被排除；
 *   3. 存储查询抛错时返回三项为 0 的空概览且不抛出异常；
 *   4. 兼容仓储层返回 { success, records } 与直接返回数组两种形态；
 *   5. 不直接依赖具体存储文件路径（storage 完全由入参注入）。
 */

const test = require('node:test');
const assert = require('node:assert');

const { overviewFromStorage } = require('../src/summary/from_storage.js');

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

/**
 * 内存 fake 仓储层：只实现 C1 的查询能力。
 *
 * @param {Array<object>} records 预置记录
 * @param {{wrap?: boolean}} [options] wrap=true 时返回 { success, records } 形态
 */
function createFakeStorage(records, options) {
  const opts = options || {};
  const calls = [];
  return {
    calls,
    async queryRecords(query) {
      calls.push(query);
      const month = query && query.month;
      const matched = records.filter(
        (item) => typeof item.date === 'string' && item.date.slice(0, 7) === month
      );
      return opts.wrap === false ? matched : { success: true, records: matched };
    }
  };
}

/** 逐笔手工累加（不使用被测实现） */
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
  }
}

test('注入 fake 存储后概览与手工计算一致', async () => {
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

  const storage = createFakeStorage(records);
  const result = await overviewFromStorage(storage, '2024-05');

  const expectedExpense = manualSum(expenseCents);

  assert.strictEqual(result.month, '2024-05');
  assertIntegerCents(result);
  assert.strictEqual(result.expense_total_cents, expectedExpense);
  assert.strictEqual(result.expense_total_cents, 30061);
  assert.strictEqual(result.income_total_cents, incomeCents);
  assert.strictEqual(result.balance_cents, incomeCents - expectedExpense);
  assert.strictEqual(result.balance_cents, 469939);

  // 分类明细：food 1234+99=1333，transport 5678+3050=8728，shopping 20000
  const byCategory = {};
  for (const item of result.category_breakdown) {
    byCategory[item.category_id] = item.amount_cents;
  }
  assert.deepStrictEqual(byCategory, {
    food: 1333,
    transport: 8728,
    shopping: 20000
  });

  // 分类金额之和等于支出合计（C5 恒等式）
  let breakdownSum = 0;
  for (const item of result.category_breakdown) breakdownSum += item.amount_cents;
  assert.strictEqual(breakdownSum, result.expense_total_cents);

  // 确实通过仓储层查询能力取数，并带上了月份条件
  assert.strictEqual(storage.calls.length, 1);
  assert.deepStrictEqual(storage.calls[0], { month: '2024-05' });
});

test('只统计所选月份：其他月份记录被排除', async () => {
  const records = [
    rec('e1', '2024-05-01', 'expense', 1000, 'food'),
    rec('i1', '2024-05-15', 'income', 5000, 'salary'),
    rec('x1', '2024-04-30', 'expense', 777777, 'food'),
    rec('y1', '2024-06-01', 'expense', 999999, 'food'),
    rec('z1', '2023-05-15', 'expense', 555555, 'food')
  ];

  const storage = createFakeStorage(records);

  const may = await overviewFromStorage(storage, '2024-05');
  assert.strictEqual(may.expense_total_cents, 1000);
  assert.strictEqual(may.income_total_cents, 5000);
  assert.strictEqual(may.balance_cents, 4000);

  const april = await overviewFromStorage(storage, '2024-04');
  assert.strictEqual(april.expense_total_cents, 777777);
  assert.strictEqual(april.income_total_cents, 0);

  const june = await overviewFromStorage(storage, '2024-06');
  assert.strictEqual(june.expense_total_cents, 999999);
});

test('空月份：三项为 0，分类为空数组', async () => {
  const storage = createFakeStorage([
    rec('e1', '2024-05-01', 'expense', 1234, 'food')
  ]);

  const result = await overviewFromStorage(storage, '2024-07');
  assert.strictEqual(result.month, '2024-07');
  assertIntegerCents(result);
  assert.strictEqual(result.expense_total_cents, 0);
  assert.strictEqual(result.income_total_cents, 0);
  assert.strictEqual(result.balance_cents, 0);
  assert.deepStrictEqual(result.category_breakdown, []);
});

test('存储查询抛错时返回空概览且不抛出异常', async () => {
  const storage = {
    async queryRecords() {
      throw new Error('storage exploded');
    }
  };

  const result = await overviewFromStorage(storage, '2024-05');
  assert.strictEqual(result.month, '2024-05');
  assert.strictEqual(result.expense_total_cents, 0);
  assert.strictEqual(result.income_total_cents, 0);
  assert.strictEqual(result.balance_cents, 0);
  assert.deepStrictEqual(result.category_breakdown, []);
});

test('同步抛错的存储同样被兜住', async () => {
  const storage = {
    queryRecords() {
      throw new Error('sync boom');
    }
  };

  const result = await overviewFromStorage(storage, '2024-05');
  assert.strictEqual(result.expense_total_cents, 0);
  assert.strictEqual(result.income_total_cents, 0);
  assert.strictEqual(result.balance_cents, 0);
  assert.deepStrictEqual(result.category_breakdown, []);
});

test('仓储层返回 success:false 时视为无记录', async () => {
  const storage = {
    async queryRecords() {
      return { success: false, error: 'storage_write_failed' };
    }
  };

  const result = await overviewFromStorage(storage, '2024-05');
  assert.strictEqual(result.expense_total_cents, 0);
  assert.strictEqual(result.income_total_cents, 0);
  assert.strictEqual(result.balance_cents, 0);
  assert.deepStrictEqual(result.category_breakdown, []);
});

test('兼容仓储层直接返回记录数组', async () => {
  const storage = createFakeStorage(
    [
      rec('e1', '2024-05-01', 'expense', 2500, 'food'),
      rec('i1', '2024-05-02', 'income', 10000, 'salary')
    ],
    { wrap: false }
  );

  const result = await overviewFromStorage(storage, '2024-05');
  assert.strictEqual(result.expense_total_cents, 2500);
  assert.strictEqual(result.income_total_cents, 10000);
  assert.strictEqual(result.balance_cents, 7500);
});

test('storage 缺失或形态非法时返回空概览', async () => {
  for (const bad of [undefined, null, 42, 'not-a-storage', {}]) {
    const result = await overviewFromStorage(bad, '2024-05');
    assert.strictEqual(result.expense_total_cents, 0);
    assert.strictEqual(result.income_total_cents, 0);
    assert.strictEqual(result.balance_cents, 0);
    assert.deepStrictEqual(result.category_breakdown, []);
  }
});

test('非法月份：不抛错，返回零值结构', async () => {
  const storage = createFakeStorage([
    rec('e1', '2024-05-01', 'expense', 1234, 'food')
  ]);

  for (const bad of ['', '2024-13', '2024-5', null, undefined, 202405]) {
    const result = await overviewFromStorage(storage, bad);
    assert.strictEqual(result.expense_total_cents, 0);
    assert.strictEqual(result.income_total_cents, 0);
    assert.strictEqual(result.balance_cents, 0);
    assert.deepStrictEqual(result.category_breakdown, []);
  }
});

test('不修改 fake 存储中的记录对象', async () => {
  const records = [
    rec('e1', '2024-05-01', 'expense', 1234, 'food'),
    rec('i1', '2024-05-02', 'income', 5000, 'salary')
  ];
  const snapshot = JSON.parse(JSON.stringify(records));

  const storage = createFakeStorage(records);
  await overviewFromStorage(storage, '2024-05');

  assert.deepStrictEqual(records, snapshot);
});