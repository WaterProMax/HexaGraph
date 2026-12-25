'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { toPercent, breakdownPercents } = require('../src/summary/percentage.js');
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

/** 百分比之和 */
function sumPercent(list) {
  let total = 0;
  for (const item of list) total += item.percent;
  return total;
}

test('toPercent 基本换算：整数向下取整', () => {
  assert.strictEqual(toPercent(5000, 10000), 50);
  assert.strictEqual(toPercent(10000, 10000), 100);
  assert.strictEqual(toPercent(0, 10000), 0);
  // 1/3 = 33.33% -> 33
  assert.strictEqual(toPercent(1, 3), 33);
  // 2/3 = 66.66% -> 66
  assert.strictEqual(toPercent(2, 3), 66);
  // 9999/10000 = 99.99% -> 99
  assert.strictEqual(toPercent(9999, 10000), 99);
});

test('toPercent 结果恒为 0–100 的整数，绝不出现 NaN', () => {
  const cases = [
    [0, 0],
    [100, 0],
    [0, 100],
    [1, 1],
    [7, 3],
    [123456, 789012]
  ];
  for (const [part, total] of cases) {
    const percent = toPercent(part, total);
    assert.ok(Number.isInteger(percent), `toPercent(${part}, ${total}) 必须是整数`);
    assert.ok(!Number.isNaN(percent), `toPercent(${part}, ${total}) 不能是 NaN`);
    assert.ok(percent >= 0 && percent <= 100, `toPercent(${part}, ${total}) 必须在 0–100`);
  }
});

test('总金额为 0 时返回 0 而不是 NaN', () => {
  assert.strictEqual(toPercent(0, 0), 0);
  assert.strictEqual(toPercent(1234, 0), 0);
  assert.ok(!Number.isNaN(toPercent(1234, 0)));

  const list = breakdownPercents(
    [
      { category_id: 'food', amount_cents: 0 },
      { category_id: 'transport', amount_cents: 0 }
    ],
    0
  );
  assert.deepStrictEqual(list, [
    { category_id: 'food', amount_cents: 0, percent: 0 },
    { category_id: 'transport', amount_cents: 0, percent: 0 }
  ]);
  for (const item of list) {
    assert.ok(!Number.isNaN(item.percent));
  }
});

test('单分类返回 100', () => {
  assert.strictEqual(toPercent(30061, 30061), 100);

  const list = breakdownPercents([{ category_id: 'food', amount_cents: 30061 }], 30061);
  assert.deepStrictEqual(list, [{ category_id: 'food', amount_cents: 30061, percent: 100 }]);
  assert.strictEqual(sumPercent(list), 100);
});

test('三项分类：百分比之和落在 99%–101%，且等于分类金额之和的占比', () => {
  const records = [
    rec('e1', 'expense', 1234, 'food'),
    rec('e2', 'expense', 5678, 'transport'),
    rec('e3', 'expense', 99, 'food'),
    rec('e4', 'expense', 20000, 'shopping'),
    rec('e5', 'expense', 3050, 'transport'),
    rec('i1', 'income', 500000, 'salary')
  ];

  const items = breakdownByCategory(records);
  const totalCents = totals(records).expense_total_cents;
  assert.strictEqual(totalCents, 30061);

  const list = breakdownPercents(items, totalCents);
  assert.strictEqual(list.length, 3);

  const sum = sumPercent(list);
  assert.ok(sum >= 99 && sum <= 101, `三项百分比之和应在 99–101，实际 ${sum}`);

  // 验收以分类金额之和为准：金额之和等于支出合计
  let amountSum = 0;
  for (const item of list) {
    amountSum += item.amount_cents;
    assert.ok(Number.isInteger(item.percent));
    assert.ok(item.percent >= 0 && item.percent <= 100);
  }
  assert.strictEqual(amountSum, totalCents);

  // 逐项与向下取整结果相差不超过 1（最大余数法只做 +1 修正）
  for (const item of list) {
    const floorPercent = Math.floor((item.amount_cents * 100) / totalCents);
    assert.ok(
      item.percent === floorPercent || item.percent === floorPercent + 1,
      `${item.category_id} 的百分比 ${item.percent} 偏离向下取整值 ${floorPercent} 过多`
    );
  }
});

test('三等分场景：合计补足到 99，落在 99%–101%', () => {
  const items = [
    { category_id: 'a', amount_cents: 1 },
    { category_id: 'b', amount_cents: 1 },
    { category_id: 'c', amount_cents: 1 }
  ];
  const list = breakdownPercents(items, 3);
  assert.strictEqual(sumPercent(list), 99);
  for (const item of list) {
    assert.ok(item.percent === 33 || item.percent === 34);
  }
});

test('随机多分类：百分比之和恒在 99%–101%，且每项为整数', () => {
  let seed = 987654321;
  for (let round = 0; round < 50; round += 1) {
    const count = 2 + (round % 4); // 2–5 个分类
    const items = [];
    let totalCents = 0;
    for (let i = 0; i < count; i += 1) {
      seed = (seed * 1103515245 + 12345) % 2147483648;
      const cents = (seed % 100000) + 1;
      items.push({ category_id: 'c' + i, amount_cents: cents });
      totalCents += cents;
    }

    const list = breakdownPercents(items, totalCents);
    const sum = sumPercent(list);
    assert.ok(sum >= 99 && sum <= 101, `第 ${round} 轮百分比之和 ${sum} 超出 99–101`);
    for (const item of list) {
      assert.ok(Number.isInteger(item.percent));
      const floorPercent = Math.floor((item.amount_cents * 100) / totalCents);
      assert.ok(item.percent === floorPercent || item.percent === floorPercent + 1);
    }
  }
});

test('非法入参不产生 NaN：非整数分、负数、非数字一律按 0 处理', () => {
  for (const bad of [NaN, Infinity, -1, 1.5, '100', null, undefined, {}]) {
    assert.strictEqual(toPercent(bad, 1000), 0);
    assert.strictEqual(toPercent(100, bad), 0);
  }

  assert.deepStrictEqual(breakdownPercents(null, 100), []);
  assert.deepStrictEqual(breakdownPercents(undefined, 100), []);
  assert.deepStrictEqual(breakdownPercents('items', 100), []);

  const list = breakdownPercents(
    [null, { category_id: 'bad', amount_cents: NaN }, { category_id: 'ok', amount_cents: 500 }],
    1000
  );
  assert.deepStrictEqual(list, [
    { category_id: 'bad', amount_cents: 0, percent: 0 },
    { category_id: 'ok', amount_cents: 500, percent: 50 }
  ]);
  for (const item of list) {
    assert.ok(!Number.isNaN(item.percent));
  }
});

test('不修改入参数组与元素对象', () => {
  const items = [
    { category_id: 'food', amount_cents: 1333 },
    { category_id: 'transport', amount_cents: 8728 }
  ];
  const snapshot = JSON.parse(JSON.stringify(items));
  const list = breakdownPercents(items, 10061);
  assert.deepStrictEqual(items, snapshot);
  assert.notStrictEqual(list[0], items[0]);
  assert.strictEqual(list[0].percent, 13);
  assert.strictEqual(list[1].percent, 86);
});

test('百分比仅用于展示：不改变金额，金额之和仍等于支出合计', () => {
  const records = [
    rec('e1', 'expense', 333, 'food'),
    rec('e2', 'expense', 333, 'transport'),
    rec('e3', 'expense', 334, 'shopping')
  ];
  const items = breakdownByCategory(records);
  const totalCents = totals(records).expense_total_cents;
  const list = breakdownPercents(items, totalCents);

  let amountSum = 0;
  for (const item of list) amountSum += item.amount_cents;
  assert.strictEqual(amountSum, totalCents);
  assert.strictEqual(totalCents, 1000);
  assert.strictEqual(sumPercent(list), 99);
});