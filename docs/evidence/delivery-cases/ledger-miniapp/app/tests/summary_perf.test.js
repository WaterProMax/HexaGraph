'use strict';

/**
 * W4-10 性能冒烟测试：2000 条记录下的月度汇总（F-05 / N-02 / M4 / C5）。
 *
 * 覆盖点：
 *   1. 构造 12 个月共 2000 条记录（含多分类与备注），对单月 monthlyOverview 调用计时，
 *      断言耗时低于测试内阈值（200ms），并断言结果正确；
 *   2. 断言全量分位求和与逐笔求和完全一致（支出合计、收入合计、结余、分类金额）；
 *   3. 断言 12 个月逐月汇总的合计与逐笔求和一致（不因数据量增大而漂移）。
 *
 * 只写测试，不改实现、不做实现优化。
 */

const test = require('node:test');
const assert = require('node:assert');

const { monthlyOverview } = require('../src/summary/index.js');

/** 单月概览耗时阈值（毫秒）：日常量级 2000 条以内应无明显卡顿 */
const PERF_THRESHOLD_MS = 200;

/** 记录总数 */
const TOTAL_RECORDS = 2000;

/** 覆盖 12 个月 */
const MONTHS = [
  '2024-01',
  '2024-02',
  '2024-03',
  '2024-04',
  '2024-05',
  '2024-06',
  '2024-07',
  '2024-08',
  '2024-09',
  '2024-10',
  '2024-11',
  '2024-12'
];

/** 支出分类（多分类） */
const EXPENSE_CATEGORIES = ['food', 'transport', 'shopping', 'housing', 'entertainment', 'medical'];

/** 收入分类 */
const INCOME_CATEGORIES = ['salary', 'bonus', 'investment'];

/** 备注池（含空备注与较长备注） */
const NOTES = [
  '',
  '午饭',
  '地铁通勤',
  '周末采购',
  '房租',
  '看电影',
  '感冒药',
  '工资',
  '年终奖',
  '理财收益',
  '这是一条比较长的备注，用来模拟用户随手写下的详细说明文字，包含标点与数字 123。'
];

/**
 * 确定性伪随机数生成器（mulberry32），保证每次运行数据一致、结果可复现。
 *
 * @param {number} seed
 * @returns {() => number} 返回 [0, 1) 的伪随机数
 */
function createRandom(seed) {
  let state = seed >>> 0;
  return function random() {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/**
 * 构造 12 个月共 2000 条记录（含多分类与备注）。
 *
 * 记录均匀分布到 12 个月，每月约 166–167 条；约 1/5 为收入记录。
 * 金额为整数分，日期为真实日历日期。
 *
 * @returns {Array<object>}
 */
function buildRecords() {
  const random = createRandom(20240515);
  const records = [];

  for (let i = 0; i < TOTAL_RECORDS; i += 1) {
    const monthKey = MONTHS[i % MONTHS.length];
    const year = Number(monthKey.slice(0, 4));
    const month = Number(monthKey.slice(5, 7));
    // 每月天数：用 Date 计算，自动处理 2 月与闰年
    const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
    const day = 1 + Math.floor(random() * daysInMonth);
    const date = `${monthKey}-${String(day).padStart(2, '0')}`;

    const isIncome = random() < 0.2;
    const type = isIncome ? 'income' : 'expense';
    const categoryPool = isIncome ? INCOME_CATEGORIES : EXPENSE_CATEGORIES;
    const categoryId = categoryPool[Math.floor(random() * categoryPool.length)];

    // 支出：1 分 ~ 50000 分（0.01 ~ 500.00 元）；收入：10000 分 ~ 1000000 分
    const amountCents = isIncome
      ? 10000 + Math.floor(random() * 990001)
      : 1 + Math.floor(random() * 50000);

    records.push({
      id: `rec-${String(i).padStart(4, '0')}`,
      date,
      type,
      amount_cents: amountCents,
      category_id: categoryId,
      note: NOTES[Math.floor(random() * NOTES.length)]
    });
  }

  return records;
}

/**
 * 逐笔分位求和（不使用被测实现）：按月份键与类型手工累加。
 *
 * @param {Array<object>} records
 * @param {string} monthKey
 * @returns {{expense: number, income: number, byCategory: Map<string, number>}}
 */
function manualSum(records, monthKey) {
  let expense = 0;
  let income = 0;
  const byCategory = new Map();

  for (const record of records) {
    if (record.date.slice(0, 7) !== monthKey) continue;
    if (record.type === 'expense') {
      expense += record.amount_cents;
      const prev = byCategory.get(record.category_id) || 0;
      byCategory.set(record.category_id, prev + record.amount_cents);
    } else if (record.type === 'income') {
      income += record.amount_cents;
    }
  }

  return { expense, income, byCategory };
}

/**
 * 计时执行 fn，返回耗时（毫秒，高精度）。
 *
 * @param {() => any} fn
 * @returns {{result: any, elapsedMs: number}}
 */
function timeIt(fn) {
  const start = process.hrtime.bigint();
  const result = fn();
  const end = process.hrtime.bigint();
  return { result, elapsedMs: Number(end - start) / 1e6 };
}

test('数据构造：12 个月共 2000 条记录，含多分类与备注', () => {
  const records = buildRecords();

  assert.strictEqual(records.length, TOTAL_RECORDS, '记录总数必须为 2000');

  const monthSet = new Set(records.map((r) => r.date.slice(0, 7)));
  assert.strictEqual(monthSet.size, 12, '必须覆盖 12 个月');
  for (const monthKey of MONTHS) {
    assert.ok(monthSet.has(monthKey), `必须包含月份 ${monthKey}`);
  }

  const expenseCategories = new Set(
    records.filter((r) => r.type === 'expense').map((r) => r.category_id)
  );
  assert.ok(expenseCategories.size >= 3, '支出必须覆盖多个分类');

  const notes = new Set(records.map((r) => r.note));
  assert.ok(notes.size >= 3, '备注必须有多种取值');
  assert.ok(
    records.some((r) => r.note === ''),
    '备注池应包含空备注'
  );

  // 每条记录字段完整、金额为整数分
  for (const record of records) {
    assert.strictEqual(typeof record.id, 'string');
    assert.match(record.date, /^\d{4}-\d{2}-\d{2}$/);
    assert.ok(record.type === 'expense' || record.type === 'income');
    assert.strictEqual(Number.isSafeInteger(record.amount_cents), true);
    assert.ok(record.amount_cents > 0);
    assert.strictEqual(typeof record.category_id, 'string');
    assert.strictEqual(typeof record.note, 'string');
  }
});

test('性能冒烟：2000 条记录下单月 monthlyOverview 耗时低于阈值且结果正确', () => {
  const records = buildRecords();
  const targetMonth = '2024-05';

  // 预热一次，避免首次 JIT 编译计入计时
  monthlyOverview(targetMonth, records);

  const { result, elapsedMs } = timeIt(() => monthlyOverview(targetMonth, records));

  // 输出实测耗时（完成定义要求）
  console.log(
    `[perf] monthlyOverview('${targetMonth}', ${records.length} 条记录) 实测耗时 ${elapsedMs.toFixed(3)} ms（阈值 ${PERF_THRESHOLD_MS} ms）`
  );

  assert.ok(
    elapsedMs < PERF_THRESHOLD_MS,
    `单月概览耗时 ${elapsedMs.toFixed(3)} ms 应低于阈值 ${PERF_THRESHOLD_MS} ms`
  );

  // 结果正确性：与逐笔求和一致
  const expected = manualSum(records, targetMonth);

  assert.strictEqual(result.month, targetMonth);
  assert.strictEqual(result.expense_total_cents, expected.expense, '支出合计必须等于逐笔求和');
  assert.strictEqual(result.income_total_cents, expected.income, '收入合计必须等于逐笔求和');
  assert.strictEqual(
    result.balance_cents,
    expected.income - expected.expense,
    '结余必须等于收入合计减支出合计'
  );

  // 分类金额之和等于支出合计（C5 恒等式）
  let breakdownSum = 0;
  for (const item of result.category_breakdown) {
    breakdownSum += item.amount_cents;
    assert.strictEqual(
      item.amount_cents,
      expected.byCategory.get(item.category_id),
      `分类 ${item.category_id} 金额必须等于逐笔求和`
    );
    assert.strictEqual(Number.isInteger(item.percent), true, '百分比必须为整数');
  }
  assert.strictEqual(breakdownSum, result.expense_total_cents, '分类金额之和必须等于支出合计');
  assert.strictEqual(
    result.category_breakdown.length,
    expected.byCategory.size,
    '分类数量必须与逐笔统计一致'
  );
});

test('全量分位求和与逐笔求和一致：12 个月逐月汇总', () => {
  const records = buildRecords();

  let totalExpense = 0;
  let totalIncome = 0;

  for (const monthKey of MONTHS) {
    const expected = manualSum(records, monthKey);
    const result = monthlyOverview(monthKey, records);

    assert.strictEqual(result.month, monthKey);
    assert.strictEqual(
      result.expense_total_cents,
      expected.expense,
      `${monthKey} 支出合计必须等于逐笔求和`
    );
    assert.strictEqual(
      result.income_total_cents,
      expected.income,
      `${monthKey} 收入合计必须等于逐笔求和`
    );
    assert.strictEqual(
      result.balance_cents,
      expected.income - expected.expense,
      `${monthKey} 结余必须等于收入合计减支出合计`
    );

    let breakdownSum = 0;
    for (const item of result.category_breakdown) {
      breakdownSum += item.amount_cents;
    }
    assert.strictEqual(
      breakdownSum,
      result.expense_total_cents,
      `${monthKey} 分类金额之和必须等于支出合计`
    );

    totalExpense += result.expense_total_cents;
    totalIncome += result.income_total_cents;
  }

  // 全量分位求和：12 个月合计必须等于全部记录的逐笔求和
  let allExpense = 0;
  let allIncome = 0;
  for (const record of records) {
    if (record.type === 'expense') allExpense += record.amount_cents;
    else if (record.type === 'income') allIncome += record.amount_cents;
  }

  assert.strictEqual(totalExpense, allExpense, '12 个月支出合计必须等于全量逐笔求和');
  assert.strictEqual(totalIncome, allIncome, '12 个月收入合计必须等于全量逐笔求和');
  assert.strictEqual(
    totalIncome - totalExpense,
    allIncome - allExpense,
    '全量结余必须等于全量收入减全量支出'
  );
});

test('性能冒烟：12 个月逐月汇总总耗时低于 12 倍单月阈值', () => {
  const records = buildRecords();

  // 预热
  for (const monthKey of MONTHS) monthlyOverview(monthKey, records);

  const { result, elapsedMs } = timeIt(() => {
    const overviews = [];
    for (const monthKey of MONTHS) overviews.push(monthlyOverview(monthKey, records));
    return overviews;
  });

  console.log(
    `[perf] 12 个月逐月 monthlyOverview 总耗时 ${elapsedMs.toFixed(3)} ms（阈值 ${PERF_THRESHOLD_MS * MONTHS.length} ms）`
  );

  assert.strictEqual(result.length, 12);
  assert.ok(
    elapsedMs < PERF_THRESHOLD_MS * MONTHS.length,
    `12 个月汇总总耗时 ${elapsedMs.toFixed(3)} ms 应低于 ${PERF_THRESHOLD_MS * MONTHS.length} ms`
  );
});