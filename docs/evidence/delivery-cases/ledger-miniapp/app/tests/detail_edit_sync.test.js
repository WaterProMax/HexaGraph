'use strict';

/**
 * W6-08 验收测试：编辑金额后列表与本月概览同步（F-07 / F-05 / N-03 / M6）。
 *
 * 场景（严格按任务卡）：
 *   本月构造一笔 35.00 元（3500 分）餐饮支出，通过详情编辑把金额改为 45.00 元（4500 分）并保存，
 *   断言：
 *     1. 列表显示值为 4500 分（列表行金额文本 '45.00'，与存储金额 4500 分一致）；
 *     2. 本月支出合计由原值增加 1000 分（3500 → 4500）；
 *     3. 该分类（餐饮）金额按新值重算，占比按新值重算且分位无误差；
 *     4. 全部以分整数比较，不涉及浮点比较。
 *
 * 走真实业务链路（不重写业务逻辑）：
 *   存储层 src/record-store.js（C1）
 *   → 详情编辑 src/detail/editor.js（C7）
 *   → 失效通知 src/detail/refresh.js（列表 / 汇总缓存）
 *   → 列表查询 src/list/query.js + 行视图 src/list/rowView.js（C6）
 *   → 月度概览 src/summary/index.js（C5）
 *
 * 隔离策略：
 *   每个用例前清空底层存储，并清除被测业务模块的 require 缓存，
 *   避免模块级缓存（refresh 的进程内缓存）在用例之间互相污染。
 */

const test = require('node:test');
const assert = require('node:assert');

const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');

/** 被测业务模块及其依赖（重新加载时一并清理，避免模块级状态串味） */
const MODULE_PATHS = [
  '../src/record-store.js',
  '../src/record.js',
  '../src/detail/editor.js',
  '../src/detail/validate.js',
  '../src/detail/dateMover.js',
  '../src/detail/remover.js',
  '../src/detail/refresh.js',
  '../src/list/query.js',
  '../src/list/filterMonth.js',
  '../src/list/filterCategory.js',
  '../src/list/searchKeyword.js',
  '../src/list/rowView.js',
  '../src/summary/index.js',
  '../src/summary/month.js',
  '../src/summary/totals.js',
  '../src/summary/category_breakdown.js',
  '../src/summary/percentage.js'
].map((p) => require.resolve(p));

/** 本月（固定月份，避免依赖系统时间） */
const MONTH = '2024-03';

/** 餐饮分类编号（来自 miniprogram/config/categories.js） */
const FOOD = 'expense_food';

/** 交通分类编号 */
const TRANSPORT = 'expense_transport';

/** 编辑前金额：35.00 元 = 3500 分 */
const BEFORE_CENTS = 3500;

/** 编辑后金额：45.00 元 = 4500 分 */
const AFTER_CENTS = 4500;

/** 金额增量：10.00 元 = 1000 分 */
const DELTA_CENTS = AFTER_CENTS - BEFORE_CENTS;

/**
 * 重新加载业务模块（模拟应用重启后重新加载业务代码，存储仍在）。
 *
 * @returns {{store: object, refresh: object, query: object, rowView: object, summary: object}}
 */
function reloadModules() {
  for (const path of MODULE_PATHS) {
    delete require.cache[path];
  }
  return {
    store: require('../src/record-store.js'),
    refresh: require('../src/detail/refresh.js'),
    query: require('../src/list/query.js'),
    rowView: require('../src/list/rowView.js'),
    summary: require('../src/summary/index.js')
  };
}

/**
 * 清空底层存储，保证用例之间互不影响。
 *
 * @returns {Promise<void>}
 */
async function resetStorage() {
  const adapter = require(ADAPTER_PATH);
  await adapter.removeItem('records');
}

/** 构造一笔合法记录输入 */
function makeInput(overrides) {
  return Object.assign(
    {
      date: MONTH + '-01',
      type: 'expense',
      amount_cents: BEFORE_CENTS,
      category_id: FOOD,
      note: '午餐'
    },
    overrides
  );
}

/**
 * 断言值是非负安全整数分（拒绝浮点、NaN、字符串）。
 *
 * @param {*} value 待断言值
 * @param {string} label 断言标签
 */
function assertCents(value, label) {
  assert.strictEqual(typeof value, 'number', label + ' 必须是数字，实际 ' + typeof value);
  assert.strictEqual(Number.isSafeInteger(value), true, label + ' 必须是整数分，实际 ' + String(value));
  assert.strictEqual(Number.isNaN(value), false, label + ' 不能是 NaN');
}

/**
 * 从概览的分类明细中取指定分类项。
 *
 * @param {object} overview C5 概览
 * @param {string} categoryId 分类编号
 * @returns {object|undefined}
 */
function findCategory(overview, categoryId) {
  return overview.category_breakdown.find((item) => item.category_id === categoryId);
}

/**
 * 通过真实链路读取“列表显示值”（C6 查询 + 行视图映射）。
 *
 * @param {object} mods reloadModules() 的返回值
 * @param {string} month 月份键
 * @returns {Promise<Array<object>>} 列表行视图
 */
async function readListRows(mods, month) {
  const records = await mods.refresh.queryList({ month });
  return records.map((record) => mods.rowView.toRowView(record, '餐饮'));
}

test('编辑金额 35.00 → 45.00 后：列表显示 4500 分、本月支出合计 +1000 分、餐饮分类金额与占比按新值重算', async () => {
  await resetStorage();

  const mods = reloadModules();
  const { store, refresh } = mods;

  // ---------- 前置：本月一笔 35.00 元餐饮支出 ----------
  const added = await store.addRecord(makeInput({ amount_cents: BEFORE_CENTS, category_id: FOOD }));
  assert.strictEqual(added.success, true, '前置写入必须成功');
  const id = added.records[0].id;
  assert.strictEqual(typeof id, 'string', '记录编号必须是字符串');

  // 先读一次，把编辑前的列表与汇总写入缓存（验证编辑后不会读到旧值）
  const beforeRows = await readListRows(mods, MONTH);
  const beforeOverview = await refresh.querySummary(MONTH);

  assert.strictEqual(beforeRows.length, 1, '编辑前列表应有 1 条');
  assert.strictEqual(beforeRows[0].id, id, '编辑前列表命中的必须是该笔记录');
  assert.strictEqual(beforeRows[0].amount, '35.00', '编辑前列表显示金额应为 35.00 元');
  assert.strictEqual(beforeRows[0].amountText, '\u221235.00', '编辑前列表带符号金额应为 −35.00');

  assertCents(beforeOverview.expense_total_cents, '编辑前本月支出合计');
  assert.strictEqual(beforeOverview.expense_total_cents, BEFORE_CENTS, '编辑前本月支出合计应为 3500 分');

  const beforeFood = findCategory(beforeOverview, FOOD);
  assert.ok(beforeFood, '编辑前分类明细应包含餐饮');
  assertCents(beforeFood.amount_cents, '编辑前餐饮分类金额');
  assert.strictEqual(beforeFood.amount_cents, BEFORE_CENTS, '编辑前餐饮分类金额应为 3500 分');
  assert.strictEqual(beforeFood.percent, 100, '编辑前餐饮占比应为 100%（唯一支出分类）');

  // ---------- 操作：通过详情编辑把金额改为 45.00 元并保存 ----------
  const saved = await refresh.saveChanges(id, { amount_cents: AFTER_CENTS });

  assert.ok(saved && typeof saved === 'object', '保存结果必须是对象');
  assert.strictEqual(saved.updated, true, '保存成功后 updated 必须为 true');
  assert.strictEqual(saved.error, undefined, '保存成功时不能带 error');
  assert.strictEqual(saved.invalidated, true, '保存成功后必须触发列表 / 汇总失效通知');
  assertCents(saved.record.amount_cents, '保存返回的记录金额');
  assert.strictEqual(saved.record.amount_cents, AFTER_CENTS, '保存返回的记录金额应为 4500 分');
  assert.strictEqual(saved.record.id, id, '保存后记录编号不变');
  assert.strictEqual(saved.record.category_id, FOOD, '保存后分类保持餐饮');

  // ---------- 断言 1：列表显示值为 4500 分 ----------
  const afterRows = await readListRows(mods, MONTH);
  assert.strictEqual(afterRows.length, 1, '编辑后列表仍应有 1 条（不产生副本）');
  assert.strictEqual(afterRows[0].id, id, '编辑后列表命中的必须是同一笔记录');
  assert.strictEqual(afterRows[0].amount, '45.00', '编辑后列表显示金额应为 45.00 元');
  assert.strictEqual(afterRows[0].amountText, '\u221245.00', '编辑后列表带符号金额应为 −45.00');
  assert.strictEqual(afterRows[0].sign, '\u2212', '支出符号必须保持为减号');
  assert.strictEqual(afterRows[0].type, 'expense', '收支类型保持支出');

  // 列表显示值换算回分必须精确等于 4500 分（整数比较，无浮点误差）
  const displayedCents = Number(afterRows[0].amount.replace('.', ''));
  assertCents(displayedCents, '列表显示金额换算的分');
  assert.strictEqual(displayedCents, AFTER_CENTS, '列表显示值必须等于 4500 分');

  // 存储层同样为新值（列表不是靠缓存返回旧值）
  const stored = await store.queryRecords({ month: MONTH });
  assert.strictEqual(stored.success, true, '读取存储必须成功');
  assert.strictEqual(stored.records.length, 1, '存储中本月仍只有 1 条');
  assertCents(stored.records[0].amount_cents, '存储中的记录金额');
  assert.strictEqual(stored.records[0].amount_cents, AFTER_CENTS, '存储中金额应为 4500 分');

  // ---------- 断言 2：本月支出合计由原值增加 1000 分 ----------
  const afterOverview = await refresh.querySummary(MONTH);

  assert.strictEqual(afterOverview.month, MONTH, '概览回显月份必须一致');
  assertCents(afterOverview.expense_total_cents, '编辑后本月支出合计');
  assert.strictEqual(afterOverview.expense_total_cents, AFTER_CENTS, '编辑后本月支出合计应为 4500 分');
  assert.strictEqual(
    afterOverview.expense_total_cents - beforeOverview.expense_total_cents,
    DELTA_CENTS,
    '本月支出合计必须较编辑前增加 1000 分'
  );
  assert.strictEqual(DELTA_CENTS, 1000, '增量常量必须为 1000 分');
  assert.strictEqual(
    afterOverview.expense_total_cents,
    beforeOverview.expense_total_cents + 1000,
    '本月支出合计必须等于原值 + 1000 分'
  );
  assert.strictEqual(afterOverview.balance_cents, -AFTER_CENTS, '结余应随支出合计同步变为 -4500 分');

  // ---------- 断言 3：该分类金额与占比按新值重算 ----------
  const afterFood = findCategory(afterOverview, FOOD);
  assert.ok(afterFood, '编辑后分类明细应包含餐饮');
  assertCents(afterFood.amount_cents, '编辑后餐饮分类金额');
  assert.strictEqual(afterFood.amount_cents, AFTER_CENTS, '编辑后餐饮分类金额应为 4500 分');
  assert.strictEqual(
    afterFood.amount_cents - beforeFood.amount_cents,
    DELTA_CENTS,
    '餐饮分类金额必须较编辑前增加 1000 分'
  );

  // 占比按新值重算：唯一支出分类，占比仍为 100%，且为整数百分比
  assert.strictEqual(typeof afterFood.percent, 'number', '占比必须是数字');
  assert.strictEqual(Number.isInteger(afterFood.percent), true, '占比必须是整数百分比');
  assert.strictEqual(afterFood.percent, 100, '编辑后餐饮占比应为 100%');

  // 分类金额之和恒等于支出合计（C5 恒等式，整数比较）
  let breakdownSum = 0;
  for (const item of afterOverview.category_breakdown) {
    assertCents(item.amount_cents, '分类明细金额');
    breakdownSum += item.amount_cents;
  }
  assert.strictEqual(breakdownSum, afterOverview.expense_total_cents, '分类金额之和必须等于支出合计');
  assert.strictEqual(breakdownSum, AFTER_CENTS, '分类金额之和必须为 4500 分');
});

test('多分类场景：餐饮金额与占比按新值重算，其他分类金额不变，占比之和落在 99%–101%', async () => {
  await resetStorage();

  const mods = reloadModules();
  const { store, refresh } = mods;

  // 本月：餐饮 35.00 元（待编辑）+ 交通 65.00 元，合计 100.00 元
  const foodAdded = await store.addRecord(
    makeInput({ date: MONTH + '-02', amount_cents: BEFORE_CENTS, category_id: FOOD, note: '午餐' })
  );
  const transportAdded = await store.addRecord(
    makeInput({ date: MONTH + '-03', amount_cents: 6500, category_id: TRANSPORT, note: '地铁' })
  );
  assert.strictEqual(foodAdded.success, true, '餐饮记录写入必须成功');
  assert.strictEqual(transportAdded.success, true, '交通记录写入必须成功');
  const foodId = foodAdded.records[0].id;

  // 预热缓存
  const beforeOverview = await refresh.querySummary(MONTH);
  assert.strictEqual(beforeOverview.expense_total_cents, 10000, '编辑前本月支出合计应为 10000 分');
  const beforeFood = findCategory(beforeOverview, FOOD);
  const beforeTransport = findCategory(beforeOverview, TRANSPORT);
  assert.ok(beforeFood && beforeTransport, '编辑前分类明细应同时包含餐饮与交通');
  assert.strictEqual(beforeFood.amount_cents, 3500, '编辑前餐饮金额应为 3500 分');
  assert.strictEqual(beforeFood.percent, 35, '编辑前餐饮占比应为 35%');
  assert.strictEqual(beforeTransport.amount_cents, 6500, '编辑前交通金额应为 6500 分');
  assert.strictEqual(beforeTransport.percent, 65, '编辑前交通占比应为 65%');

  // 编辑餐饮金额 3500 → 4500
  const saved = await refresh.saveChanges(foodId, { amount_cents: AFTER_CENTS });
  assert.strictEqual(saved.updated, true, '保存成功后 updated 必须为 true');
  assert.strictEqual(saved.invalidated, true, '保存成功后必须触发失效通知');

  const afterOverview = await refresh.querySummary(MONTH);
  const afterFood = findCategory(afterOverview, FOOD);
  const afterTransport = findCategory(afterOverview, TRANSPORT);
  assert.ok(afterFood && afterTransport, '编辑后分类明细应同时包含餐饮与交通');

  // 本月支出合计 = 4500 + 6500 = 11000 分，较编辑前增加 1000 分
  assertCents(afterOverview.expense_total_cents, '编辑后本月支出合计');
  assert.strictEqual(afterOverview.expense_total_cents, 11000, '编辑后本月支出合计应为 11000 分');
  assert.strictEqual(
    afterOverview.expense_total_cents - beforeOverview.expense_total_cents,
    DELTA_CENTS,
    '本月支出合计必须较编辑前增加 1000 分'
  );

  // 餐饮金额按新值重算
  assertCents(afterFood.amount_cents, '编辑后餐饮分类金额');
  assert.strictEqual(afterFood.amount_cents, AFTER_CENTS, '编辑后餐饮金额应为 4500 分');
  assert.strictEqual(
    afterFood.amount_cents - beforeFood.amount_cents,
    DELTA_CENTS,
    '餐饮金额必须较编辑前增加 1000 分'
  );

  // 交通金额不受影响
  assertCents(afterTransport.amount_cents, '编辑后交通分类金额');
  assert.strictEqual(afterTransport.amount_cents, 6500, '交通金额不应被改动');

  // 占比按新值重算：4500 / 11000 = 40.9% → 40%；6500 / 11000 = 59.0% → 59%
  assert.strictEqual(Number.isInteger(afterFood.percent), true, '餐饮占比必须是整数百分比');
  assert.strictEqual(Number.isInteger(afterTransport.percent), true, '交通占比必须是整数百分比');
  assert.strictEqual(afterFood.percent, 40, '编辑后餐饮占比应为 40%');
  assert.strictEqual(afterTransport.percent, 59, '编辑后交通占比应为 59%');
  assert.notStrictEqual(afterFood.percent, beforeFood.percent, '餐饮占比必须按新值重算');

  // 占比之和落在 99%–101%（N-04）
  const percentSum = afterFood.percent + afterTransport.percent;
  assert.ok(percentSum >= 99 && percentSum <= 101, '占比之和必须落在 99%–101%，实际 ' + percentSum);

  // 分类金额之和等于支出合计（整数比较，分位无误差）
  let breakdownSum = 0;
  for (const item of afterOverview.category_breakdown) {
    assertCents(item.amount_cents, '分类明细金额');
    breakdownSum += item.amount_cents;
  }
  assert.strictEqual(breakdownSum, afterOverview.expense_total_cents, '分类金额之和必须等于支出合计');
  assert.strictEqual(breakdownSum, 11000, '分类金额之和必须为 11000 分');

  // 列表显示值同步为新值
  const rows = await readListRows(mods, MONTH);
  assert.strictEqual(rows.length, 2, '编辑后列表应有 2 条');
  const foodRow = rows.find((row) => row.id === foodId);
  assert.ok(foodRow, '列表应包含被编辑的餐饮记录');
  assert.strictEqual(foodRow.amount, '45.00', '列表显示金额应为 45.00 元');
  assert.strictEqual(Number(foodRow.amount.replace('.', '')), AFTER_CENTS, '列表显示值必须等于 4500 分');
});

test('编辑金额后跨月记录不受影响：其他月份合计与分类明细保持原值', async () => {
  await resetStorage();

  const mods = reloadModules();
  const { store, refresh } = mods;

  // 本月餐饮 35.00 元（待编辑）+ 上月餐饮 20.00 元
  const currentAdded = await store.addRecord(
    makeInput({ date: MONTH + '-05', amount_cents: BEFORE_CENTS, category_id: FOOD })
  );
  const prevAdded = await store.addRecord(
    makeInput({ date: '2024-02-10', amount_cents: 2000, category_id: FOOD })
  );
  assert.strictEqual(currentAdded.success, true);
  assert.strictEqual(prevAdded.success, true);
  const id = currentAdded.records[0].id;

  // 预热两个月份的缓存
  const prevBefore = await refresh.querySummary('2024-02');
  assert.strictEqual(prevBefore.expense_total_cents, 2000, '上月支出合计应为 2000 分');

  const saved = await refresh.saveChanges(id, { amount_cents: AFTER_CENTS });
  assert.strictEqual(saved.updated, true);
  assert.strictEqual(saved.invalidated, true);

  const currentAfter = await refresh.querySummary(MONTH);
  const prevAfter = await refresh.querySummary('2024-02');

  assert.strictEqual(currentAfter.expense_total_cents, AFTER_CENTS, '本月支出合计应为 4500 分');
  assert.strictEqual(prevAfter.expense_total_cents, 2000, '上月支出合计不应被改动');
  assert.strictEqual(
    prevAfter.expense_total_cents,
    prevBefore.expense_total_cents,
    '上月支出合计必须与编辑前一致'
  );

  const prevFood = findCategory(prevAfter, FOOD);
  assert.ok(prevFood, '上月分类明细应包含餐饮');
  assert.strictEqual(prevFood.amount_cents, 2000, '上月餐饮金额不应被改动');
  assert.strictEqual(prevFood.percent, 100, '上月餐饮占比不应被改动');
});