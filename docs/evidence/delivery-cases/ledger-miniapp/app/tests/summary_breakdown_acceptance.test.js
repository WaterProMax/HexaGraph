'use strict';

/**
 * W4-09 验收测试：分类金额与占比（F-05 / N-03 / N-04 / M4 / C5）。
 *
 * 全部断言都走真实业务模块 src/summary/index.js 的 monthlyOverview（C5 月度概览），
 * 不重写业务逻辑，只校验对外契约：
 *   1. 本月 3 个分类支出：各分类金额之和 === 支出合计，精确到分无误差；
 *   2. 三项百分比之和落在 99%–101%，且每项为整数；
 *   3. 修改某笔金额后，分类金额与支出合计同步变化；
 *   4. 含收入的月份里，收入不进入分类构成。
 */

const test = require('node:test');
const assert = require('node:assert');

const { monthlyOverview } = require('../src/summary/index.js');

const MONTH = '2024-05';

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

/** 本月 3 个分类的支出 + 1 笔收入（收入不得进入分类构成） */
function buildMayRecords() {
  return [
    rec('e1', '2024-05-02', 'expense', 1234, 'food'),
    rec('e2', '2024-05-08', 'expense', 5678, 'transport'),
    rec('e3', '2024-05-15', 'expense', 99, 'food'),
    rec('e4', '2024-05-20', 'expense', 20000, 'shopping'),
    rec('e5', '2024-05-28', 'expense', 3050, 'transport'),
    rec('i1', '2024-05-01', 'income', 500000, 'salary'),
    rec('i2', '2024-05-25', 'income', 12345, 'bonus')
  ];
}

/** 分类金额之和（整数分） */
function sumAmounts(list) {
  let total = 0;
  for (const item of list) total += item.amount_cents;
  return total;
}

/** 百分比之和 */
function sumPercents(list) {
  let total = 0;
  for (const item of list) total += item.percent;
  return total;
}

/** 把分类明细转成 { category_id: amount_cents } */
function toAmountMap(list) {
  const map = {};
  for (const item of list) map[item.category_id] = item.amount_cents;
  return map;
}

test('本月 3 个分类：各分类金额之和在分位等于支出合计，无误差', () => {
  const records = buildMayRecords();
  const overview = monthlyOverview(MONTH, records);

  assert.strictEqual(overview.month, MONTH);
  assert.strictEqual(overview.category_breakdown.length, 3, '本月应恰好 3 个支出分类');

  // 逐笔分位累加得到的期望值（1234 + 99 = 1333；5678 + 3050 = 8728；20000）
  assert.deepStrictEqual(toAmountMap(overview.category_breakdown), {
    food: 1333,
    transport: 8728,
    shopping: 20000
  });

  // 支出合计 = 1333 + 8728 + 20000 = 30061 分
  assert.strictEqual(overview.expense_total_cents, 30061);

  // 核心验收：分类金额之和 === 支出合计，精确到分
  assert.strictEqual(
    sumAmounts(overview.category_breakdown),
    overview.expense_total_cents,
    '分类金额之和必须与支出合计在分位完全相等'
  );

  // 每项金额都是正整数分，不存在浮点误差
  for (const item of overview.category_breakdown) {
    assert.ok(Number.isInteger(item.amount_cents), '分类金额必须是整数分');
    assert.ok(item.amount_cents > 0, '分类金额必须为正');
    assert.strictEqual(typeof item.category_id, 'string');
  }
});

test('三项百分比之和落在 99%–101%，且每项为整数百分比', () => {
  const overview = monthlyOverview(MONTH, buildMayRecords());
  const list = overview.category_breakdown;

  assert.strictEqual(list.length, 3);
  const percentSum = sumPercents(list);
  assert.ok(
    percentSum >= 99 && percentSum <= 101,
    `三项百分比之和应落在 99–101，实际 ${percentSum}`
  );

  for (const item of list) {
    assert.ok(Number.isInteger(item.percent), `${item.category_id} 的百分比必须是整数`);
    assert.ok(!Number.isNaN(item.percent), `${item.category_id} 的百分比不能是 NaN`);
    assert.ok(item.percent >= 0 && item.percent <= 100, `${item.category_id} 的百分比应在 0–100`);
  }

  // 百分比只做展示：不改变金额，金额之和仍等于支出合计
  assert.strictEqual(sumAmounts(list), overview.expense_total_cents);
});

test('修改某笔金额后，分类金额与支出合计同步变化', () => {
  const before = monthlyOverview(MONTH, buildMayRecords());
  const beforeMap = toAmountMap(before.category_breakdown);
  assert.strictEqual(before.expense_total_cents, 30061);

  // 把 food 分类的 e1 从 1234 分改为 2000 分（+766 分）
  const records = buildMayRecords();
  const target = records.find((r) => r.id === 'e1');
  assert.ok(target, '测试数据中应存在记录 e1');
  target.amount_cents = 2000;

  const after = monthlyOverview(MONTH, records);
  const afterMap = toAmountMap(after.category_breakdown);

  const delta = 2000 - 1234;
  assert.strictEqual(afterMap.food, beforeMap.food + delta, 'food 分类金额应同步增加');
  assert.strictEqual(after.expense_total_cents, before.expense_total_cents + delta, '支出合计应同步增加');
  assert.strictEqual(afterMap.transport, beforeMap.transport, '未修改的分类金额不变');
  assert.strictEqual(afterMap.shopping, beforeMap.shopping, '未修改的分类金额不变');

  // 修改后恒等式依然成立
  assert.strictEqual(sumAmounts(after.category_breakdown), after.expense_total_cents);
  assert.strictEqual(after.expense_total_cents, 30827);

  // 百分比之和仍在 99%–101%
  const percentSum = sumPercents(after.category_breakdown);
  assert.ok(percentSum >= 99 && percentSum <= 101, `修改后百分比之和应在 99–101，实际 ${percentSum}`);

  // 反向修改（减少金额）同样同步
  const records2 = buildMayRecords();
  records2.find((r) => r.id === 'e4').amount_cents = 15000;
  const after2 = monthlyOverview(MONTH, records2);
  assert.strictEqual(toAmountMap(after2.category_breakdown).shopping, 15000);
  assert.strictEqual(after2.expense_total_cents, before.expense_total_cents - 5000);
  assert.strictEqual(sumAmounts(after2.category_breakdown), after2.expense_total_cents);
});

test('含收入的月份：收入不进入分类构成，也不冲减支出合计', () => {
  const records = buildMayRecords();
  const overview = monthlyOverview(MONTH, records);

  // 收入合计独立统计
  assert.strictEqual(overview.income_total_cents, 500000 + 12345);
  assert.strictEqual(overview.balance_cents, overview.income_total_cents - overview.expense_total_cents);

  // 分类构成里只有 3 个支出分类，不含任何收入分类
  const ids = overview.category_breakdown.map((item) => item.category_id);
  assert.deepStrictEqual(ids.slice().sort(), ['food', 'shopping', 'transport']);
  assert.ok(!ids.includes('salary'), '收入分类 salary 不得出现在分类构成中');
  assert.ok(!ids.includes('bonus'), '收入分类 bonus 不得出现在分类构成中');

  // 分类金额之和只等于支出合计，绝不包含收入
  const amountSum = sumAmounts(overview.category_breakdown);
  assert.strictEqual(amountSum, overview.expense_total_cents);
  assert.notStrictEqual(amountSum, overview.income_total_cents);
  assert.ok(amountSum < overview.income_total_cents, '分类金额之和不应包含收入金额');

  // 收入金额变化不影响分类构成
  const records2 = buildMayRecords();
  records2.find((r) => r.id === 'i1').amount_cents = 999999;
  const overview2 = monthlyOverview(MONTH, records2);
  assert.deepStrictEqual(overview2.category_breakdown, overview.category_breakdown);
  assert.strictEqual(overview2.expense_total_cents, overview.expense_total_cents);
  assert.strictEqual(overview2.income_total_cents, 999999 + 12345);
});

test('只有收入的月份：分类构成为空，支出合计为 0', () => {
  const records = [
    rec('i1', '2024-05-03', 'income', 88888, 'salary'),
    rec('i2', '2024-05-19', 'income', 11112, 'bonus')
  ];
  const overview = monthlyOverview(MONTH, records);

  assert.deepStrictEqual(overview.category_breakdown, []);
  assert.strictEqual(overview.expense_total_cents, 0);
  assert.strictEqual(overview.income_total_cents, 100000);
  assert.strictEqual(sumAmounts(overview.category_breakdown), overview.expense_total_cents);
});

test('其他月份记录不参与本月分类构成，恒等式仍成立', () => {
  const records = buildMayRecords().concat([
    rec('x1', '2024-04-30', 'expense', 7777, 'food'),
    rec('x2', '2024-06-01', 'expense', 8888, 'shopping'),
    rec('x3', '2024-05-31', 'expense', 1, 'fun')
  ]);

  const overview = monthlyOverview(MONTH, records);
  const map = toAmountMap(overview.category_breakdown);

  assert.strictEqual(map.food, 1333, '4 月的 food 支出不得计入 5 月');
  assert.strictEqual(map.shopping, 20000, '6 月的 shopping 支出不得计入 5 月');
  assert.strictEqual(map.fun, 1, '5 月 31 日的记录应计入 5 月');
  assert.strictEqual(overview.category_breakdown.length, 4);
  assert.strictEqual(sumAmounts(overview.category_breakdown), overview.expense_total_cents);
  assert.strictEqual(overview.expense_total_cents, 30061 + 1);
});