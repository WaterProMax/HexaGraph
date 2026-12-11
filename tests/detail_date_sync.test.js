'use strict';

/**
 * 修改日期后跨月份“扣除 + 计入”的验收测试（F-07 / F-03 / F-05 / M6）。
 *
 * 场景（本月 = 2025-03，上月 = 2025-02）：
 *   1. 构造本月一笔支出（2025-03-20，2580 分）；
 *   2. 通过详情把日期改到上月 15 日（2025-02-15）：
 *        - 本月支出合计减少该笔金额（本月只剩另一笔 1000 分，目标笔不再计入）；
 *        - 上月支出合计增加该笔金额（上月 = 该笔金额）；
 *        - 列表按新日期显示，且该笔在全部记录中只出现一次（无副本、总数不变）；
 *   3. 再改回本月更早日期（2025-03-02）：
 *        - 计入本月，本月合计恢复为该笔金额；
 *        - 不重复计入（该笔仍只出现一次，上月合计回到 0）。
 *
 * 断言全部走真实业务模块：
 *   - 详情改日期：src/detail/dateMover.js（moveDate）
 *   - 详情读取：  src/detail/loader.js（loadRecord）
 *   - 列表查询：  src/list/query.js（queryRecords）
 *   - 月度汇总：  src/summary/index.js（monthlyOverview）
 *   - 存储层：    src/record-store.js（addRecord / queryRecords）
 *
 * 隔离策略：每个用例前清空底层存储，并清除被测业务模块的 require 缓存，
 * 避免模块级状态在用例之间互相污染。
 */

const test = require('node:test');
const assert = require('node:assert');

const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');

/** 被测业务模块及其依赖（重新加载时一并清理） */
const MODULE_PATHS = [
  '../src/record-store.js',
  '../src/record.js',
  '../src/detail/loader.js',
  '../src/detail/dateMover.js',
  '../src/list/query.js',
  '../src/list/filterMonth.js',
  '../src/list/filterCategory.js',
  '../src/list/searchKeyword.js',
  '../src/summary/index.js',
  '../src/summary/month.js',
  '../src/summary/totals.js',
  '../src/summary/category_breakdown.js',
  '../src/summary/percentage.js'
].map((p) => require.resolve(p));

/** 本月 / 上月（固定日期，避免依赖系统时钟） */
const CURRENT_MONTH = '2025-03';
const PREVIOUS_MONTH = '2025-02';

/** 目标笔：本月 20 日的支出 */
const TARGET_DATE = '2025-03-20';
const TARGET_AMOUNT = 2580;

/** 另一笔本月支出（用于验证“减少该笔金额”而不是“清零”） */
const OTHER_DATE = '2025-03-05';
const OTHER_AMOUNT = 1000;

/** 改到上月 15 日 */
const MOVED_DATE = '2025-02-15';

/** 再改回本月更早日期 */
const MOVED_BACK_DATE = '2025-03-02';

/**
 * 重新加载业务模块（模拟应用重启后重新加载业务代码，存储仍在）。
 *
 * @returns {{store: object, loader: object, mover: object, list: object, summary: object}}
 */
function reloadModules() {
  for (const path of MODULE_PATHS) {
    delete require.cache[path];
  }
  return {
    store: require('../src/record-store.js'),
    loader: require('../src/detail/loader.js'),
    mover: require('../src/detail/dateMover.js'),
    list: require('../src/list/query.js'),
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
      date: TARGET_DATE,
      type: 'expense',
      amount_cents: TARGET_AMOUNT,
      category_id: 'expense_food',
      note: '午餐'
    },
    overrides
  );
}

/**
 * 读取某月支出合计（走真实 C5 月度概览）。
 *
 * @param {object} summary 汇总模块
 * @param {object} store 存储模块
 * @param {string} month 月份键 YYYY-MM
 * @returns {Promise<number>}
 */
async function expenseTotalOf(summary, store, month) {
  const all = await store.queryRecords();
  assert.strictEqual(all.success, true, '读取全部记录必须成功');
  const overview = summary.monthlyOverview(month, all.records);
  assert.strictEqual(overview.month, month, '概览应回显所选月份');
  return overview.expense_total_cents;
}

/**
 * 读取某月列表（走真实 C6 列表查询）。
 *
 * @param {object} list 列表模块
 * @param {string} month 月份键 YYYY-MM
 * @returns {Promise<Array<object>>}
 */
async function listOf(list, month) {
  const result = await list.queryRecords({ month });
  assert.ok(Array.isArray(result), '列表查询必须返回数组');
  return result;
}

/**
 * 统计全部记录中某编号出现的次数（用于验证“只出现一次、无重复”）。
 *
 * @param {object} store 存储模块
 * @param {string} id 记录编号
 * @returns {Promise<number>}
 */
async function countById(store, id) {
  const all = await store.queryRecords();
  assert.strictEqual(all.success, true);
  return all.records.filter((item) => item && item.id === id).length;
}

test('改到上月 15 日后：本月合计扣除该笔、上月合计计入该笔、列表按新日期显示且只出现一次', async () => {
  await resetStorage();

  const { store, loader, mover, list, summary } = reloadModules();

  // 前置：本月两笔支出
  const target = await store.addRecord(
    makeInput({ date: TARGET_DATE, amount_cents: TARGET_AMOUNT, note: '目标笔' })
  );
  assert.strictEqual(target.success, true, '前置写入目标笔必须成功');
  const targetId = target.records[0].id;

  const other = await store.addRecord(
    makeInput({ date: OTHER_DATE, amount_cents: OTHER_AMOUNT, note: '另一笔' })
  );
  assert.strictEqual(other.success, true, '前置写入另一笔必须成功');
  const otherId = other.records[1].id;

  // 前置断言：本月合计 = 两笔之和，上月为 0
  assert.strictEqual(
    await expenseTotalOf(summary, store, CURRENT_MONTH),
    TARGET_AMOUNT + OTHER_AMOUNT,
    '改日期前本月支出合计应为两笔之和'
  );
  assert.strictEqual(
    await expenseTotalOf(summary, store, PREVIOUS_MONTH),
    0,
    '改日期前上月支出合计应为 0'
  );

  const totalBefore = (await store.queryRecords()).records.length;
  assert.strictEqual(totalBefore, 2, '改日期前记录总数为 2');

  // 详情页读取该笔，确认改日期前详情日期
  const detailBefore = await loader.loadRecord(targetId);
  assert.strictEqual(detailBefore.success, true, '详情读取必须成功');
  assert.strictEqual(detailBefore.record.date, TARGET_DATE, '详情应显示原日期');

  // 通过详情把日期改到上月 15 日
  const moved = await mover.moveDate(targetId, MOVED_DATE);
  assert.strictEqual(moved.success, true, '改日期必须成功');
  assert.strictEqual(moved.updated, true, '改日期成功时 updated 必须为 true');
  assert.strictEqual(moved.from_month, CURRENT_MONTH, 'from_month 应为本月');
  assert.strictEqual(moved.to_month, PREVIOUS_MONTH, 'to_month 应为上月');
  assert.strictEqual(moved.record.id, targetId, '记录编号必须不变');
  assert.strictEqual(moved.record.date, MOVED_DATE, '返回记录日期必须为新日期');

  // 1) 本月支出合计减少该笔金额（只剩另一笔）
  assert.strictEqual(
    await expenseTotalOf(summary, store, CURRENT_MONTH),
    OTHER_AMOUNT,
    '改到上月后本月支出合计应减少该笔金额'
  );

  // 2) 上月支出合计增加该笔金额
  assert.strictEqual(
    await expenseTotalOf(summary, store, PREVIOUS_MONTH),
    TARGET_AMOUNT,
    '改到上月后上月支出合计应增加该笔金额'
  );

  // 3) 列表按新日期显示
  const previousList = await listOf(list, PREVIOUS_MONTH);
  assert.strictEqual(previousList.length, 1, '上月列表应只有该笔');
  assert.strictEqual(previousList[0].id, targetId, '上月列表命中的必须是同一编号');
  assert.strictEqual(previousList[0].date, MOVED_DATE, '列表应按新日期显示');
  assert.strictEqual(previousList[0].amount_cents, TARGET_AMOUNT, '列表金额保持原值');

  const currentList = await listOf(list, CURRENT_MONTH);
  assert.strictEqual(currentList.length, 1, '本月列表应只剩另一笔');
  assert.strictEqual(currentList[0].id, otherId, '本月列表应只剩另一笔');
  assert.ok(
    currentList.every((item) => item.id !== targetId),
    '本月列表不能再出现该笔'
  );

  // 4) 该笔只出现一次、记录总数不变、无重复
  assert.strictEqual(await countById(store, targetId), 1, '该笔在全部记录中只能出现一次');
  const allAfter = await store.queryRecords();
  assert.strictEqual(allAfter.records.length, totalBefore, '记录总数必须不变');
  const ids = allAfter.records.map((item) => item.id);
  assert.strictEqual(new Set(ids).size, ids.length, '全部记录中不能出现重复编号');

  // 5) 详情再次读取，日期已更新且其余字段保持原值
  const detailAfter = await loader.loadRecord(targetId);
  assert.strictEqual(detailAfter.success, true);
  assert.strictEqual(detailAfter.record.date, MOVED_DATE, '详情应显示新日期');
  assert.strictEqual(detailAfter.record.amount_cents, TARGET_AMOUNT, '详情金额保持原值');
  assert.strictEqual(detailAfter.record.type, 'expense', '详情收支类型保持原值');
  assert.strictEqual(detailAfter.record.category_id, 'expense_food', '详情分类保持原值');
  assert.strictEqual(detailAfter.record.note, '目标笔', '详情备注保持原值');
});

test('再改回本月更早日期后：计入本月且不重复计入', async () => {
  await resetStorage();

  const { store, loader, mover, list, summary } = reloadModules();

  const target = await store.addRecord(
    makeInput({ date: TARGET_DATE, amount_cents: TARGET_AMOUNT, note: '目标笔' })
  );
  assert.strictEqual(target.success, true);
  const targetId = target.records[0].id;

  const other = await store.addRecord(
    makeInput({ date: OTHER_DATE, amount_cents: OTHER_AMOUNT, note: '另一笔' })
  );
  assert.strictEqual(other.success, true);

  // 先改到上月 15 日
  const movedOut = await mover.moveDate(targetId, MOVED_DATE);
  assert.strictEqual(movedOut.success, true, '改到上月必须成功');
  assert.strictEqual(
    await expenseTotalOf(summary, store, CURRENT_MONTH),
    OTHER_AMOUNT,
    '改到上月后本月合计应减少该笔金额'
  );
  assert.strictEqual(
    await expenseTotalOf(summary, store, PREVIOUS_MONTH),
    TARGET_AMOUNT,
    '改到上月后上月合计应为该笔金额'
  );

  // 再改回本月更早日期（2025-03-02，早于另一笔的 2025-03-05）
  const movedBack = await mover.moveDate(targetId, MOVED_BACK_DATE);
  assert.strictEqual(movedBack.success, true, '改回本月必须成功');
  assert.strictEqual(movedBack.updated, true, '改回本月成功时 updated 必须为 true');
  assert.strictEqual(movedBack.from_month, PREVIOUS_MONTH, 'from_month 应为上月');
  assert.strictEqual(movedBack.to_month, CURRENT_MONTH, 'to_month 应为本月');
  assert.strictEqual(movedBack.record.id, targetId, '记录编号必须不变');
  assert.strictEqual(movedBack.record.date, MOVED_BACK_DATE, '返回记录日期必须为更早日期');

  // 1) 本月合计恢复为该笔金额（两笔之和，且该笔只计一次）
  assert.strictEqual(
    await expenseTotalOf(summary, store, CURRENT_MONTH),
    TARGET_AMOUNT + OTHER_AMOUNT,
    '改回本月后本月支出合计应恢复为该笔金额（只计一次）'
  );

  // 2) 上月合计回到 0，说明没有残留重复计入
  assert.strictEqual(
    await expenseTotalOf(summary, store, PREVIOUS_MONTH),
    0,
    '改回本月后上月支出合计应回到 0'
  );

  // 3) 本月列表按新日期显示，且该笔只出现一次
  const currentList = await listOf(list, CURRENT_MONTH);
  assert.strictEqual(currentList.length, 2, '本月列表应有 2 条');
  const targetInList = currentList.filter((item) => item.id === targetId);
  assert.strictEqual(targetInList.length, 1, '该笔在本月列表中只能出现一次');
  assert.strictEqual(targetInList[0].date, MOVED_BACK_DATE, '列表应按更早的新日期显示');
  assert.strictEqual(targetInList[0].amount_cents, TARGET_AMOUNT, '列表金额保持原值');

  // 列表按日期倒序：2025-03-05（另一笔）在前，2025-03-02（该笔）在后
  assert.deepStrictEqual(
    currentList.map((item) => item.date),
    [OTHER_DATE, MOVED_BACK_DATE],
    '列表应按日期倒序显示'
  );

  // 4) 上月列表为空，该笔不再出现在上月
  const previousList = await listOf(list, PREVIOUS_MONTH);
  assert.strictEqual(previousList.length, 0, '上月列表应为空');
  assert.ok(
    previousList.every((item) => item.id !== targetId),
    '上月列表不能再出现该笔'
  );

  // 5) 全部记录中该笔只出现一次，总数不变
  assert.strictEqual(await countById(store, targetId), 1, '该笔在全部记录中只能出现一次');
  const allAfter = await store.queryRecords();
  assert.strictEqual(allAfter.records.length, 2, '记录总数必须保持为 2');
  const ids = allAfter.records.map((item) => item.id);
  assert.strictEqual(new Set(ids).size, ids.length, '全部记录中不能出现重复编号');

  // 6) 详情读到更早的新日期，其余字段保持原值
  const detail = await loader.loadRecord(targetId);
  assert.strictEqual(detail.success, true);
  assert.strictEqual(detail.record.date, MOVED_BACK_DATE, '详情应显示更早的新日期');
  assert.strictEqual(detail.record.amount_cents, TARGET_AMOUNT, '详情金额保持原值');
  assert.strictEqual(detail.record.note, '目标笔', '详情备注保持原值');
});

test('单笔支出改到上月后：本月合计为 0、上月合计为该笔金额，记录总数不变且无重复', async () => {
  await resetStorage();

  const { store, mover, list, summary } = reloadModules();

  const added = await store.addRecord(
    makeInput({ date: TARGET_DATE, amount_cents: TARGET_AMOUNT, note: '唯一一笔' })
  );
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  assert.strictEqual(
    await expenseTotalOf(summary, store, CURRENT_MONTH),
    TARGET_AMOUNT,
    '改日期前本月合计应为该笔金额'
  );

  const moved = await mover.moveDate(id, MOVED_DATE);
  assert.strictEqual(moved.success, true);

  // 本月合计为 0（该笔已从本月扣除）
  assert.strictEqual(
    await expenseTotalOf(summary, store, CURRENT_MONTH),
    0,
    '改到上月后本月支出合计应为 0'
  );
  // 上月合计为该笔金额
  assert.strictEqual(
    await expenseTotalOf(summary, store, PREVIOUS_MONTH),
    TARGET_AMOUNT,
    '改到上月后上月支出合计应为该笔金额'
  );

  // 记录总数不变且无重复
  const all = await store.queryRecords();
  assert.strictEqual(all.records.length, 1, '记录总数必须保持为 1');
  assert.strictEqual(all.records[0].id, id, '记录编号必须不变');
  assert.strictEqual(all.records[0].date, MOVED_DATE, '存储中的日期必须为新日期');

  // 列表：本月为空，上月只有该笔且按新日期显示
  assert.strictEqual((await listOf(list, CURRENT_MONTH)).length, 0, '本月列表应为空');
  const previousList = await listOf(list, PREVIOUS_MONTH);
  assert.strictEqual(previousList.length, 1, '上月列表应只有该笔');
  assert.strictEqual(previousList[0].id, id);
  assert.strictEqual(previousList[0].date, MOVED_DATE, '列表应按新日期显示');

  // 分类明细与支出合计一致（该笔只计入上月）
  const previousOverview = summary.monthlyOverview(PREVIOUS_MONTH, all.records);
  const food = previousOverview.category_breakdown.find(
    (item) => item.category_id === 'expense_food'
  );
  assert.ok(food, '上月分类明细应包含 expense_food');
  assert.strictEqual(food.amount_cents, TARGET_AMOUNT, '上月分类明细金额应为该笔金额');
  assert.strictEqual(
    previousOverview.expense_total_cents,
    TARGET_AMOUNT,
    '上月支出合计应等于该笔金额'
  );
});