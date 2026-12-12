'use strict';

/**
 * W8-04 联调：月度概览（F-04 / F-05 / N-03 / N-04 / C5）
 *
 * 链路（全部走真实实现，不 mock 业务逻辑）：
 *   记账面板保存入口 src/panel/save.js#saveRecord
 *     → 存储层 C1 src/record-store.js#addRecord
 *       → 本地存储适配器 src/storage/adapter.js（Node 下为进程内 Map）
 *     → 概览接口 C5 src/summary/index.js#monthlyOverview
 *       （以及存储对接层 src/summary/from_storage.js#overviewFromStorage）
 *
 * 断言口径（完成定义）：
 *   - 金额一律按“分”整数比较，不使用浮点；
 *   - 支出合计 = 5 笔支出之和；收入合计 = 该笔收入；结余 = 收入 − 支出；
 *   - 3 个分类的支出：分类金额之和 === 支出合计（精确到分，无误差）；
 *   - 各分类百分比为整数，且三项之和落在 99–101。
 */

const test = require('node:test');
const assert = require('node:assert');

const adapter = require('../../src/storage/adapter.js');
const recordStore = require('../../src/record-store.js');
const { saveRecord, createPanelState } = require('../../src/panel/save.js');
const { monthlyOverview } = require('../../src/summary/index.js');
const { overviewFromStorage } = require('../../src/summary/from_storage.js');
const { sumCents, formatCents } = require('../../src/summary/money.js');

/** 统计月份（固定值，避免依赖真实当前时间） */
const MONTH = '2024-05';

/** 真实分类配置中的支出分类 id（C3） */
const CAT_FOOD = 'expense_food';
const CAT_TRANSPORT = 'expense_transport';
const CAT_SHOPPING = 'expense_shopping';

/** 真实分类配置中的收入分类 id（C3） */
const CAT_SALARY = 'income_salary';

/** 5 笔支出（分） */
const EXPENSE_CENTS = [1234, 5678, 99, 20000, 3050];

/** 1 笔收入（分） */
const INCOME_CENTS = 500000;

/** 5 笔支出对应的分类（3 个分类：餐饮 2 笔、交通 2 笔、购物 1 笔） */
const EXPENSE_CATEGORIES = [CAT_FOOD, CAT_TRANSPORT, CAT_FOOD, CAT_SHOPPING, CAT_TRANSPORT];

/** 5 笔支出的日期（均落在 MONTH 内） */
const EXPENSE_DATES = [
  '2024-05-01',
  '2024-05-05',
  '2024-05-12',
  '2024-05-20',
  '2024-05-31'
];

/** 该笔收入的日期 */
const INCOME_DATE = '2024-05-15';

/**
 * 清空真实存储（适配器在 Node 下使用进程内 Map）。
 * @returns {Promise<void>}
 */
async function resetRealStorage() {
  await adapter.removeItem(recordStore.RECORDS_KEY);
}

/**
 * 通过真实记账入口（面板保存）写入一笔记录。
 *
 * @param {object} input { amount_cents, category_id, type, date, note }
 * @returns {Promise<object>} saveRecord 的返回结果
 */
async function saveThroughPanel(input) {
  const state = createPanelState();
  state.amount_cents = input.amount_cents;
  state.type = input.type;
  state.selectedCategoryId = input.category_id;
  state.date = input.date;
  state.month = input.date.slice(0, 7);
  state.note = input.note === undefined ? '' : input.note;
  return saveRecord(state);
}

/**
 * 通过真实记账入口写入本月 5 笔支出 + 1 笔收入。
 *
 * @returns {Promise<void>}
 */
async function seedMonthThroughPanel() {
  for (let i = 0; i < EXPENSE_CENTS.length; i += 1) {
    const result = await saveThroughPanel({
      amount_cents: EXPENSE_CENTS[i],
      category_id: EXPENSE_CATEGORIES[i],
      type: 'expense',
      date: EXPENSE_DATES[i],
      note: '支出' + (i + 1)
    });
    assert.strictEqual(result.saved, true, `第 ${i + 1} 笔支出应保存成功：${JSON.stringify(result)}`);
  }

  const incomeResult = await saveThroughPanel({
    amount_cents: INCOME_CENTS,
    category_id: CAT_SALARY,
    type: 'income',
    date: INCOME_DATE,
    note: '工资'
  });
  assert.strictEqual(incomeResult.saved, true, `收入应保存成功：${JSON.stringify(incomeResult)}`);
}

/**
 * 断言某个值是非负整数分（不使用浮点比较）。
 *
 * @param {*} value
 * @param {string} label
 */
function assertIntegerCents(value, label) {
  assert.strictEqual(typeof value, 'number', `${label} 必须是数字，实际 ${String(value)}`);
  assert.strictEqual(Number.isInteger(value), true, `${label} 必须是整数分，实际 ${String(value)}`);
  assert.strictEqual(Number.isNaN(value), false, `${label} 不能是 NaN`);
}

/**
 * 断言概览结构符合 C5 契约。
 *
 * @param {object} overview
 */
function assertC5Shape(overview) {
  assert.ok(overview && typeof overview === 'object', '概览必须是对象');
  assert.strictEqual(overview.month, MONTH, '概览应回显所选月份');
  assertIntegerCents(overview.expense_total_cents, 'expense_total_cents');
  assertIntegerCents(overview.income_total_cents, 'income_total_cents');
  assertIntegerCents(overview.balance_cents, 'balance_cents');
  assert.ok(Array.isArray(overview.category_breakdown), 'category_breakdown 必须是数组');
  for (const item of overview.category_breakdown) {
    assert.strictEqual(typeof item.category_id, 'string', '分类项必须有 category_id');
    assertIntegerCents(item.amount_cents, `分类 ${item.category_id} 的 amount_cents`);
    assertIntegerCents(item.percent, `分类 ${item.category_id} 的 percent`);
  }
}

test('联调：真实记账入口写入 5 笔支出 + 1 笔收入后，概览合计与结余正确', async () => {
  await resetRealStorage();
  await seedMonthThroughPanel();

  // 存储层确实落盘了 6 条记录（真实链路，不是内存假数据）
  const stored = await recordStore.queryRecords({ month: MONTH });
  assert.strictEqual(stored.success, true, '存储查询应成功');
  assert.strictEqual(stored.records.length, 6, '本月应有 6 条记录（5 支出 + 1 收入）');

  // 调用概览接口 C5
  const overview = monthlyOverview(MONTH, stored.records);
  assertC5Shape(overview);

  const expectedExpense = sumCents(EXPENSE_CENTS);
  assert.strictEqual(expectedExpense, 30061, '5 笔支出之和应为 30061 分');

  // 支出合计等于 5 笔之和
  assert.strictEqual(overview.expense_total_cents, expectedExpense);
  // 收入合计等于该笔收入
  assert.strictEqual(overview.income_total_cents, INCOME_CENTS);
  // 结余等于两者之差
  assert.strictEqual(overview.balance_cents, INCOME_CENTS - expectedExpense);
  assert.strictEqual(overview.balance_cents, 469939);
  assert.strictEqual(
    overview.balance_cents,
    overview.income_total_cents - overview.expense_total_cents,
    '结余必须恒等于收入合计减支出合计'
  );

  // 分整数展示（两位小数），确认没有浮点误差
  assert.strictEqual(formatCents(overview.expense_total_cents), '300.61');
  assert.strictEqual(formatCents(overview.income_total_cents), '5000.00');
  assert.strictEqual(formatCents(overview.balance_cents), '4699.39');

  await resetRealStorage();
});

test('联调：3 个分类的支出，分类金额之和等于支出合计，百分比为整数且三项之和在 99–101', async () => {
  await resetRealStorage();
  await seedMonthThroughPanel();

  const stored = await recordStore.queryRecords({ month: MONTH });
  assert.strictEqual(stored.success, true, '存储查询应成功');

  const overview = monthlyOverview(MONTH, stored.records);
  assertC5Shape(overview);

  const breakdown = overview.category_breakdown;

  // 恰好 3 个支出分类
  assert.strictEqual(breakdown.length, 3, '本月支出应恰好落在 3 个分类上');
  const ids = breakdown.map((item) => item.category_id).sort();
  assert.deepStrictEqual(ids, [CAT_FOOD, CAT_SHOPPING, CAT_TRANSPORT].sort());

  // 各分类金额（分）与逐笔手工累加一致
  const expectedByCategory = {
    [CAT_FOOD]: 1234 + 99,
    [CAT_TRANSPORT]: 5678 + 3050,
    [CAT_SHOPPING]: 20000
  };
  for (const item of breakdown) {
    assert.strictEqual(
      item.amount_cents,
      expectedByCategory[item.category_id],
      `分类 ${item.category_id} 金额应为 ${expectedByCategory[item.category_id]} 分`
    );
  }

  // 分类金额之和 === 支出合计（精确到分，无误差）
  const breakdownSum = sumCents(breakdown.map((item) => item.amount_cents));
  assert.strictEqual(breakdownSum, overview.expense_total_cents);
  assert.strictEqual(breakdownSum, 30061);

  // 各分类百分比为整数
  for (const item of breakdown) {
    assert.strictEqual(
      Number.isInteger(item.percent),
      true,
      `分类 ${item.category_id} 的百分比必须是整数，实际 ${String(item.percent)}`
    );
    assert.ok(item.percent >= 0 && item.percent <= 100, `分类 ${item.category_id} 百分比应在 0–100`);
  }

  // 三项百分比之和落在 99–101
  const percentSum = breakdown.reduce((acc, item) => acc + item.percent, 0);
  assert.ok(
    percentSum >= 99 && percentSum <= 101,
    `三项百分比之和应落在 99–101，实际 ${percentSum}`
  );

  await resetRealStorage();
});

test('联调：经存储对接层 overviewFromStorage 读取真实存储，结果与直接调用 C5 一致', async () => {
  await resetRealStorage();
  await seedMonthThroughPanel();

  const viaStorage = await overviewFromStorage(recordStore, MONTH);
  assertC5Shape(viaStorage);

  const stored = await recordStore.queryRecords({ month: MONTH });
  const direct = monthlyOverview(MONTH, stored.records);

  assert.deepStrictEqual(viaStorage, direct, '对接层结果应与直接调用 C5 完全一致');

  const expectedExpense = sumCents(EXPENSE_CENTS);
  assert.strictEqual(viaStorage.expense_total_cents, expectedExpense);
  assert.strictEqual(viaStorage.income_total_cents, INCOME_CENTS);
  assert.strictEqual(viaStorage.balance_cents, INCOME_CENTS - expectedExpense);

  const breakdownSum = sumCents(viaStorage.category_breakdown.map((item) => item.amount_cents));
  assert.strictEqual(breakdownSum, viaStorage.expense_total_cents);

  const percentSum = viaStorage.category_breakdown.reduce((acc, item) => acc + item.percent, 0);
  assert.ok(percentSum >= 99 && percentSum <= 101, `百分比之和应落在 99–101，实际 ${percentSum}`);

  await resetRealStorage();
});

test('联调：其他月份记录不污染本月概览', async () => {
  await resetRealStorage();
  await seedMonthThroughPanel();

  // 通过真实入口补记一笔上月支出与一笔下月收入
  const prev = await saveThroughPanel({
    amount_cents: 777777,
    category_id: CAT_FOOD,
    type: 'expense',
    date: '2024-04-30',
    note: '上月'
  });
  assert.strictEqual(prev.saved, true, '上月记录应保存成功');

  const next = await saveThroughPanel({
    amount_cents: 888888,
    category_id: CAT_SALARY,
    type: 'income',
    date: '2024-06-01',
    note: '下月'
  });
  assert.strictEqual(next.saved, true, '下月记录应保存成功');

  const stored = await recordStore.queryRecords({ month: MONTH });
  const overview = monthlyOverview(MONTH, stored.records);

  assert.strictEqual(overview.expense_total_cents, sumCents(EXPENSE_CENTS));
  assert.strictEqual(overview.income_total_cents, INCOME_CENTS);
  assert.strictEqual(overview.balance_cents, INCOME_CENTS - sumCents(EXPENSE_CENTS));

  // 跨月记录确实计入各自月份，说明不是被整体丢弃
  const april = monthlyOverview('2024-04', (await recordStore.queryRecords({ month: '2024-04' })).records);
  assert.strictEqual(april.expense_total_cents, 777777);
  assert.strictEqual(april.income_total_cents, 0);

  const june = monthlyOverview('2024-06', (await recordStore.queryRecords({ month: '2024-06' })).records);
  assert.strictEqual(june.expense_total_cents, 0);
  assert.strictEqual(june.income_total_cents, 888888);

  await resetRealStorage();
});

test('联调：分位精度——0.10 元 + 0.20 元 = 0.30 元，无浮点误差', async () => {
  await resetRealStorage();

  const first = await saveThroughPanel({
    amount_cents: 10,
    category_id: CAT_FOOD,
    type: 'expense',
    date: '2024-05-02',
    note: ''
  });
  assert.strictEqual(first.saved, true);

  const second = await saveThroughPanel({
    amount_cents: 20,
    category_id: CAT_FOOD,
    type: 'expense',
    date: '2024-05-03',
    note: ''
  });
  assert.strictEqual(second.saved, true);

  const stored = await recordStore.queryRecords({ month: MONTH });
  const overview = monthlyOverview(MONTH, stored.records);

  assert.strictEqual(overview.expense_total_cents, 30);
  assert.strictEqual(formatCents(overview.expense_total_cents), '0.30');
  assert.strictEqual(overview.income_total_cents, 0);
  assert.strictEqual(overview.balance_cents, -30);
  assert.strictEqual(overview.category_breakdown.length, 1);
  assert.strictEqual(overview.category_breakdown[0].amount_cents, 30);
  assert.strictEqual(overview.category_breakdown[0].percent, 100);

  await resetRealStorage();
});
